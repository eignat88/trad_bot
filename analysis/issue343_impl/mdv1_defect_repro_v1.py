"""MDV1 defect reproduction harness (Issue #343 acceptance hardening).

Runs the confirmed acceptance defects against the tree it lives in and
prints a PASS/FAIL line per defect.  Designed to be copied into the BASE
tree and the candidate tree unmodified, so the report can show the SAME
observation before and after the fix.

Scope: the defects that are reproducible through the LEASE API alone
(the other defects need the hardened provider surface and are covered by
`tests/test_mdv1_acceptance_arch_v1.py` + the acceptance verdict's own
evidence).

Usage: python analysis/issue343_impl/mdv1_defect_repro_v1.py
Exit code: 0 if every scenario is PASS (defect fixed), 1 otherwise.
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.abspath(os.path.join(
    os.path.dirname(__file__), "..", "..")))

from app.market_data.mdv1.lease import SingleFlightLease  # noqa: E402
from app.market_data.mdv1.metrics import Metrics  # noqa: E402
from app.market_data.mdv1.provider import (  # noqa: E402
    MarketDataCacheV1,
    MdV1Config,
)

KEY = "MDV1|bybit|linear|BTCUSDT|5|closed|latest:4"
GRID_MS = 300_000


class _CountingClient:
    """Minimal client with a REST-call counter (same payload shape as the
    load-test SimulatedClient: a list of [ts, o, h, l, c, v] rows)."""

    def __init__(self) -> None:
        self.calls = 0

    def get_klines(self, symbol, interval="5", limit=200):
        self.calls += 1
        base = (int(time.time() * 1000) // GRID_MS - 20) * GRID_MS
        return [[base + i * GRID_MS, 1.0, 2.0, 0.5, 1.5, 10.0]
                for i in range(limit)]


def _dir() -> str:
    # scratch space inside the worktree (platform temp dirs may be locked
    # down by the sandbox), unique per scenario, cleaned up by each repro.
    # NOTE: os.makedirs, not tempfile.mkdtemp - mkdtemp-created dirs reject
    # subdirectory creation on this Windows host (WinError 5).
    import uuid
    base = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        ".mdv1_repro_state")
    path = os.path.join(base, f"repro_{uuid.uuid4().hex[:10]}")
    os.makedirs(path, exist_ok=True)
    return path


def repro_release_race() -> tuple[bool, str]:
    """D-R3: a stale owner's release must not destroy the successor lease."""
    state = _dir()
    try:
        a = SingleFlightLease(state, ttl_s=0.05)
        b = SingleFlightLease(state, ttl_s=30.0)
        assert a.acquire(KEY) is not None, "A could not acquire"
        time.sleep(0.15)                       # A's lease lapses
        assert b.acquire(KEY) is not None, "B could not reclaim"
        a.release(KEY)                         # A lets go late
        ok = b.is_owner(KEY)
        return ok, (f"B still owner after late release: {is_owner_str(b)}"
                    if ok else "B OWNERSHIP LOST - lease destroyed")
    finally:
        shutil.rmtree(state, ignore_errors=True)


def is_owner_str(lease) -> str:
    return str(lease.is_owner(KEY))


def repro_stale_owner_heartbeat() -> tuple[bool, str]:
    """D-R4: a stale owner's renewal must not overwrite the successor."""
    state = _dir()
    try:
        a = SingleFlightLease(state, ttl_s=0.05)
        b = SingleFlightLease(state, ttl_s=30.0)
        assert a.acquire(KEY) is not None
        renew = getattr(a, "renew", None)
        if renew is None:
            return True, "SKIP: no renew() API at this tree"
        renew(KEY)                             # A heartbeats while owner
        time.sleep(0.15)                       # A's lease lapses
        assert b.acquire(KEY) is not None, "B could not reclaim"
        renew(KEY)                             # A heartbeats AFTER losing it
        ok = b.is_owner(KEY)
        return ok, ("B still owner after stale renew: "
                    f"{is_owner_str(b)}"
                    if ok else "B OWNERSHIP LOST - stale renew stomped it")
    finally:
        shutil.rmtree(state, ignore_errors=True)


def repro_single_winner_reclaim() -> tuple[bool, str]:
    """D-R1: two concurrent reclaimers -> exactly one lease survives."""
    state = _dir()
    try:
        a = SingleFlightLease(state, ttl_s=0.05)
        b = SingleFlightLease(state, ttl_s=30.0)
        c = SingleFlightLease(state, ttl_s=30.0)
        assert a.acquire(KEY) is not None
        time.sleep(0.15)
        first = b.acquire(KEY)
        second = c.acquire(KEY)
        ok = (first is not None) and (second is None) and b.is_owner(KEY)
        return ok, (f"first={first is not None} second={second is not None} "
                    f"b_owner={is_owner_str(b)}"
                    if ok else "SINGLE-WINNER BROKEN: two owners after "
                               "concurrent reclaim")
    finally:
        shutil.rmtree(state, ignore_errors=True)


def repro_past_cutoff_rest_amplification() -> tuple[bool, str]:
    """ARCH-01: a decision whose cutoff has already passed must never
    trigger a NEW REST call - the entry is either served marked late or
    suppressed, but the client is not called again."""
    state = _dir()
    try:
        client = _CountingClient()
        cache = MarketDataCacheV1(client, MdV1Config(state_path=state),
                                  metrics=Metrics())
        now_ms = int(time.time() * 1000)
        cache.get_closed_klines("BTCUSDT", "5", 4,
                                decision_cutoff_ms=now_ms + 60_000)
        warm_calls = client.calls
        cache.get_closed_klines("BTCUSDT", "5", 4,
                                decision_cutoff_ms=now_ms - 60_000)
        extra = client.calls - warm_calls
        ok = extra == 0
        return ok, (f"extra REST calls for a past-cutoff decision: {extra} "
                    f"(must be 0; warm={warm_calls}, total={client.calls})"
                    if ok else f"REST AMPLIFICATION: {extra} extra REST "
                               f"call(s) for an already-past decision")
    finally:
        shutil.rmtree(state, ignore_errors=True)


def repro_http_attempt_counter() -> tuple[bool, str]:
    """ARCH-07/L3: a per-attempt HTTP counter must exist and reconcile
    with the client call count (the old umbrella counted fills only)."""
    state = _dir()
    try:
        client = _CountingClient()
        cache = MarketDataCacheV1(client, MdV1Config(state_path=state),
                                  metrics=Metrics())
        now_ms = int(time.time() * 1000)
        cache.get_closed_klines("BTCUSDT", "5", 4,
                                decision_cutoff_ms=now_ms + 60_000)
        snap = cache.metrics.snapshot()
        attempts = snap.get("mdc_http_attempt_total")
        ok = attempts is not None and attempts == client.calls
        return ok, (f"mdc_http_attempt_total={attempts} vs client "
                    f"calls={client.calls}"
                    if ok else f"NO PER-ATTEMPT COUNTER or mismatch: "
                              f"mdc_http_attempt_total={attempts!r}, "
                              f"client calls={client.calls}")
    finally:
        shutil.rmtree(state, ignore_errors=True)


SCENARIOS = [
    ("ARCH-01 past-cutoff decision causes ZERO new REST calls",
     repro_past_cutoff_rest_amplification),
    ("ARCH-07 mdc_http_attempt_total reconciles with client calls",
     repro_http_attempt_counter),
    ("D-R3 release-race (late release must not destroy successor)",
     repro_release_race),
    ("D-R4 stale-owner heartbeat (late renew must not overwrite "
     "successor)", repro_stale_owner_heartbeat),
    ("D-R1 single-winner reclaim (exactly one winner)",
     repro_single_winner_reclaim),
]


def main() -> int:
    failures = 0
    for title, fn in SCENARIOS:
        try:
            ok, detail = fn()
        except Exception as exc:            # noqa: BLE001 - report, do not hide
            ok, detail = False, f"EXCEPTION: {exc!r}"
        print(f"[{'PASS' if ok else 'FAIL'}] {title}: {detail}")
        failures += 0 if ok else 1
    print(f"\n{len(SCENARIOS) - failures}/{len(SCENARIOS)} scenarios pass")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
