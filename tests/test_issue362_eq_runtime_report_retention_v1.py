import weakref
from types import SimpleNamespace

import pytest

from app.research.me_entry_quality_prospective_oos_v1 import runtime_service


class Report(dict):
    pass


class StopProbe(Exception):
    pass


def test_unbounded_runtime_releases_reports(monkeypatch):
    refs = []
    service = SimpleNamespace(last_cycle=None)

    def cycle():
        report = Report(cycle=len(refs))
        refs.append(weakref.ref(report))
        service.last_cycle = report
        return report

    def sleep(_):
        assert sum(ref() is not None for ref in refs) <= 1

        if len(refs) >= 1000:
            raise StopProbe()

    service.cycle = cycle
    monkeypatch.setattr(runtime_service.time, "sleep", sleep)

    with pytest.raises(StopProbe):
        runtime_service.RuntimeService.run(service)

    assert len(refs) == 1000


def test_finite_runtime_preserves_reports(monkeypatch):
    service = SimpleNamespace(cycle=lambda: {"ok": True})

    monkeypatch.setattr(
        runtime_service.time, "sleep", lambda _: None
    )

    reports = runtime_service.RuntimeService.run(
        service, max_cycles=5
    )

    assert reports == [{"ok": True}] * 5

    assert runtime_service.RuntimeService.run(
        service, max_cycles=0
    ) == []
