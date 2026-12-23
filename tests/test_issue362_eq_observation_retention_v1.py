import datetime as dt
from types import SimpleNamespace

import pytest

from app.research.me_entry_quality_prospective_oos_v1.observation_capture import (
    ObservationCapture,
)
from app.research.me_entry_quality_prospective_oos_v1.runtime_service import (
    RuntimeService,
)


NOW = dt.datetime(2026, 12, 22, tzinfo=dt.timezone.utc)


def record(cap, i, now=NOW):
    return cap.record_decision_input(
        execution_cycle_id=f"probe:{i}",
        observed_at=now,
        received_at=now,
        decision_at=now,
        symbol="BTCUSDT",
        observed_market_price=100.0,
        mark_price=None,
        price_source="OFFLINE_TEST",
    )


def test_capture_memory_bound():
    cap = ObservationCapture("test", max_rows=1024)

    for i in range(100_000):
        record(cap, i)

    assert len(cap.rows) == 1024
    assert cap.total_recorded == 100_000
    assert cap.capacity_evictions == 98_976
    assert cap.rows[0].execution_cycle_id == "probe:98976"
    assert cap.rows[-1].execution_cycle_id == "probe:99999"


def test_capture_failure_memory_bound():
    cap = ObservationCapture("test", max_failures=128)

    def fail():
        raise RuntimeError("Simulated repository error")

    for _ in range(10_000):
        assert cap.safe(fail) is None

    assert len(cap.failed) == 128
    assert cap.total_failures == 10_000

    report = cap.retention_report(NOW)
    assert report["capture_failures"] == 10_000


def test_retention_uses_correct_cutoff():
    cap = ObservationCapture("test", retention_days=90)

    record(cap, 1, NOW - dt.timedelta(days=91))
    record(cap, 2, NOW - dt.timedelta(days=90))
    record(cap, 3, NOW - dt.timedelta(days=1))

    report = cap.retention_report(NOW)

    assert report["kept_rows"] == 2
    assert report["dropped_rows"] == 1
    assert cap.total_recorded == 3


def test_zero_retention():
    cap = ObservationCapture(
        "test",
        max_rows=0,
        max_failures=0,
    )

    obs = record(cap, 1)

    assert obs.execution_cycle_id == "probe:1"
    assert cap.rows == []
    assert cap.total_recorded == 1
    assert cap.capacity_evictions == 1


def test_negative_limits_rejected():
    with pytest.raises(ValueError):
        ObservationCapture("test", max_rows=-1)

    with pytest.raises(ValueError):
        ObservationCapture("test", max_failures=-1)


def test_runtime_persists_every_feed_observation():
    persisted = []

    repo = SimpleNamespace(
        insert_execution_observation=persisted.append
    )

    cap = ObservationCapture("test", max_rows=2)

    service = SimpleNamespace(
        repository=repo,
        market_feed=object(),
        observation_capture=cap,
        run_key="test-run",
        cycle_count=1,
        _exit_gaps={},
        _gap_counters={},
    )

    symbols = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]

    RuntimeService._persist_feed_health(service, symbols, NOW)

    assert len(persisted) == 3
    assert len(cap.rows) == 2
    assert cap.capacity_evictions == 1
    assert [row.symbol for row in persisted] == symbols
    assert all(
        row.source_coverage["kind"] == "MARKET_FEED_HEALTH"
        for row in persisted
    )