import gc
import datetime as dt
import tracemalloc

from app.research.me_entry_quality_prospective_oos_v1.observation_capture import (
    ObservationCapture,
)

NOW = dt.datetime.now(dt.timezone.utc)
SYMBOLS = [f"TEST{i:02d}USDT" for i in range(23)]


def run(label, limit, count):
    gc.collect()
    tracemalloc.start()

    cap = ObservationCapture(
        "issue362-benchmark",
        max_rows=limit,
        max_failures=128
    )

    print(f"\nMODE: {label}")

    checkpoints = {1000, 10000, 30000, 60000, 100000}

    for i in range(count):

        if i % 3 == 0:
            coverage = {
                "kind": "MARKET_FEED_HEALTH",
                "counters": {"requests": i},
                "required_symbol_freshness": {
                    s: {
                        "age_s": float(i % 60),
                        "fresh": True
                    }
                    for s in SYMBOLS
                },
                "coverage": {
                    "rows": 120,
                    "complete": True
                }
            }
        else:
            coverage = {
                "kind": "EXIT_EVAL",
                "bars_evaluated": 1,
                "expected_bars": 1,
                "data_gap": False,
                "gap_state": "NONE"
            }

        cap.record_decision_input(
            execution_cycle_id=f"probe:{i}",
            observed_at=NOW,
            received_at=NOW,
            decision_at=NOW,
            symbol=SYMBOLS[i % len(SYMBOLS)],
            observed_market_price=100.0,
            mark_price=None,
            price_source="OFFLINE_TEST",
            source_coverage=coverage
        )

        if i + 1 in checkpoints:
            gc.collect()

            current, peak = tracemalloc.get_traced_memory()

            print(
                f"processed={i+1:>6}",
                f"retained={len(cap.rows):>6}",
                f"evicted={cap.capacity_evictions:>6}",
                f"current_mib={current/1048576:.3f}",
                f"peak_mib={peak/1048576:.3f}"
            )

    assert cap.total_recorded == count

    if limit is not None:
        assert len(cap.rows) == min(count, limit)
        assert cap.capacity_evictions == max(0, count - limit)
    else:
        assert len(cap.rows) == count

    tracemalloc.stop()


run("BASELINE", None, 30000)
run("PATCH_B", 1024, 100000)

print("\nBENCHMARK_COMPLETE")