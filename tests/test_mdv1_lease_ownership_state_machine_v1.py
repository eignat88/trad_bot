"""MDV1 lease — ownership state machine hardening tests (Issue #331).

RF-S04 regression: ``_prune_owned()`` treated an UNVERIFIABLE read
(transient CORRUPT) as a confirmed loss and dropped the ownership
bookkeeping while the physical lease was still present and ours, so
``release(KEY_A)`` became a no-op (RELEASE_A=FAIL).  The same class of
defect exists in ``renew_owned()``, where every state != STATE_OK also
dropped the record.

This suite drives the UNIFIED ownership state machine:

    CONFIRMED_OWNED / CONFIRMED_RELEASED / CONFIRMED_LOST / INDETERMINATE

Rules under test: a bookkeeping record may be dropped ONLY on a
CONFIRMED outcome (lease absent / claim superseded / release completed)
with an exact generation-token match — never on an indeterminate read,
a transient I/O error or lock unavailability.  TTL expiry is processed
only with the heartbeat checked under the key lock, and a concurrent
renew re-registers its generation (no TOCTOU between check and cleanup).

OS01..OS15 (acceptance table of
MDV1_LEASE_OWNERSHIP_STATE_MACHINE_HARDENING_V1).  All concurrency is
forced deterministically via gated hooks and events.
"""
from __future__ import annotations

import os
import threading
import unittest

try:
    from tests.test_mdv1_acceptance_arch_v1 import ArchTestBase, FakeClock
except ImportError:  # direct unittest run from inside tests/
    from test_mdv1_acceptance_arch_v1 import ArchTestBase, FakeClock

from app.market_data.mdv1.lease import (
    LeaseStateError,
    SingleFlightLease,
)

KEY_A = "MDV1|bybit|linear|BTCUSDT|5|closed|latest:4"
KEY_B = "MDV1|bybit|linear|ETHUSDT|5|closed|latest:4"


def _registry(lease: SingleFlightLease) -> dict[str, str]:
    reg = getattr(lease, "_owned", None)
    if reg is None:
        return {}
    with lease._owned_lock:
        return dict(reg)


class _FlakyLock:
    """Raise ``LeaseStateError`` for the first N key-lock acquisitions."""

    def __init__(self, lease: SingleFlightLease, failures: int) -> None:
        self._orig = lease._key_lock
        self.remaining = failures

    def __call__(self, key: str, timeout_s: float | None = None):
        if self.remaining > 0:
            self.remaining -= 1
            raise LeaseStateError("transient key-lock failure (injected)")
        return self._orig(key, timeout_s=timeout_s)


class TestOwnershipStateMachine(ArchTestBase):
    """OS01..OS15 — unified ownership outcome classification."""

    def setUp(self) -> None:
        super().setUp()
        self.clock = FakeClock(start=1_000_000.0)
        self.lease = SingleFlightLease(self.state, ttl_s=30.0,
                                       clock=self.clock)
        self._orig_read = self.lease._read_lease_state

    def tearDown(self) -> None:
        self.lease._read_lease_state = self._orig_read
        super().tearDown()

    # -- fault injection helpers ------------------------------------
    def _corrupt_reads(self, fail: dict, key: str) -> None:
        """One unverifiable read for ``key`` (transient CORRUPT)."""
        path = self.lease._lease_path(key)
        orig = self._orig_read

        def flaky(p):
            if fail["n"] > 0 and p == path:
                fail["n"] -= 1
                return None, "corrupt"
            return orig(p)

        self.lease._read_lease_state = flaky

    def _partial_reads(self, fail: dict, key: str) -> None:
        """One PARTIAL (mid-write) read for ``key``."""
        path = self.lease._lease_path(key)
        orig = self._orig_read

        def flaky(p):
            if fail["n"] > 0 and p == path:
                fail["n"] -= 1
                return None, "partial"
            return orig(p)

        self.lease._read_lease_state = flaky

    # OS01: the exact RF-S04 reproduction ---------------------------
    def test_os01_rf_s04_replay_corrupt_read_at_prune(self):
        info_a = self.lease.acquire(KEY_A)
        self.assertIsNotNone(info_a)

        fail = {"n": 1}
        self._corrupt_reads(fail, KEY_A)
        self.lease.acquire(KEY_B)          # runs _prune_owned()
        self.lease._read_lease_state = self._orig_read
        # NB: the hardened sweep may not even READ a live record (the
        # in-memory pre-filter) — the injected fault then cannot fire,
        # which is itself defence in depth.  What MUST hold either way:
        self.assertIsNotNone(self.lease.holder(KEY_A),
                             "LEASE_A=PRESENT")
        self.assertTrue(self.lease.is_owner(KEY_A),
                        "OWNERSHIP_A=RETAINED (a read fault is NOT a loss)")
        self.assertEqual(_registry(self.lease).get(KEY_A),
                         info_a.owner_token)
        self.lease.release(KEY_A)          # RELEASE_A must succeed
        self.assertIsNone(self.lease.holder(KEY_A), "RELEASE_A=PASS")
        self.assertTrue(self.lease.is_owner(KEY_B))
        self.lease.release(KEY_B)

    # OS02: CORRUPT at the prune confirm keeps ownership --------------
    def test_os02_corrupt_at_prune_keeps_ownership(self):
        info_a = self.lease.acquire(KEY_A)
        self.clock.advance(31.0)           # A becomes a prune candidate
        fail = {"n": 1}
        self._corrupt_reads(fail, KEY_A)
        self.lease.acquire(KEY_B)          # prune confirm reads A
        self.lease._read_lease_state = self._orig_read
        self.assertEqual(fail["n"], 0)
        self.assertEqual(_registry(self.lease).get(KEY_A),
                         info_a.owner_token,
                         "INDETERMINATE must never drop the record")
        self.assertTrue(self.lease.is_owner(KEY_A))
        self.lease.release(KEY_A)
        self.lease.release(KEY_B)

    # OS03: PARTIAL at the prune confirm keeps ownership --------------
    def test_os03_partial_at_prune_keeps_ownership(self):
        info_a = self.lease.acquire(KEY_A)
        self.clock.advance(31.0)
        fail = {"n": 1}
        self._partial_reads(fail, KEY_A)
        self.lease.acquire(KEY_B)
        self.lease._read_lease_state = self._orig_read
        self.assertEqual(fail["n"], 0)
        self.assertEqual(_registry(self.lease).get(KEY_A),
                         info_a.owner_token,
                         "PARTIAL (mid-write) is INDETERMINATE, not a loss")
        self.assertTrue(self.lease.is_owner(KEY_A))
        self.lease.release(KEY_A)
        self.lease.release(KEY_B)

    # OS04: transient read error at renew keeps ownership -------------
    def test_os04_read_error_at_renew_keeps_ownership(self):
        info_a = self.lease.acquire(KEY_A)
        fail = {"n": 1}
        self._corrupt_reads(fail, KEY_A)
        self.assertFalse(self.lease.renew(KEY_A),
                         "a read fault fails the renew (fail-closed)")
        self.lease._read_lease_state = self._orig_read
        self.assertEqual(fail["n"], 0)
        self.assertEqual(_registry(self.lease).get(KEY_A),
                         info_a.owner_token,
                         "INDETERMINATE renew must keep the record")
        self.assertTrue(self.lease.is_owner(KEY_A))
        self.assertTrue(self.lease.renew(KEY_A),
                        "the retry renews normally")
        self.lease.release(KEY_A)

    # OS05: lock timeout keeps ownership ------------------------------
    def test_os05_lock_timeout_keeps_ownership(self):
        info_a = self.lease.acquire(KEY_A)
        self.lease._key_lock = _FlakyLock(self.lease, failures=3)
        self.assertFalse(self.lease.renew(KEY_A))      # timeout
        self.lease.release(KEY_A)                      # timeout
        self.assertFalse(self.lease.renew(KEY_A))      # timeout
        self.lease._key_lock = self.lease.__class__._key_lock.__get__(
            self.lease)
        self.assertEqual(_registry(self.lease).get(KEY_A),
                         info_a.owner_token,
                         "lock unavailability is INDETERMINATE")
        self.assertTrue(self.lease.is_owner(KEY_A))
        self.lease.release(KEY_A)
        self.assertIsNone(self.lease.holder(KEY_A))

    # OS06: concurrent prune and renew — a live claim is never lost ---
    def test_os06_concurrent_prune_and_renew_keep_claim(self):
        info_a = self.lease.acquire(KEY_A)
        self.clock.advance(31.0)           # expired -> prune candidate

        ev_renew_waiting = threading.Event()
        ev_go = threading.Event()
        orig_renew_owned = self.lease.renew_owned

        def gated_renew_owned(key, owner_token):
            ev_renew_waiting.set()
            ev_go.wait(timeout=30.0)
            return orig_renew_owned(key, owner_token)

        self.lease.renew_owned = gated_renew_owned
        renew_result: list[bool] = []

        def renews() -> None:
            renew_result.append(self.lease.renew(KEY_A))

        t = threading.Thread(target=renews)
        t.start()
        self.assertTrue(ev_renew_waiting.wait(timeout=30.0))
        # prune runs (and drops the expired record) BEFORE the renew
        self.assertIsNotNone(self.lease.acquire(KEY_B))
        ev_go.set()
        t.join(timeout=30.0)
        self.lease.renew_owned = orig_renew_owned

        self.assertEqual(renew_result, [True],
                         "the concurrent renew must succeed")
        self.assertEqual(_registry(self.lease).get(KEY_A),
                         info_a.owner_token,
                         "a successful renew RE-REGISTERS its generation")
        self.assertTrue(self.lease.is_owner(KEY_A),
                        "the renewed claim is alive and manageable")
        self.assertIsNotNone(self.lease.holder(KEY_A))
        self.lease.release(KEY_A)          # full management retained
        self.assertIsNone(self.lease.holder(KEY_A))
        self.lease.release(KEY_B)

    # OS07: stale cleanup vs reclaim — the new generation wins ----------
    def test_os07_concurrent_prune_and_reclaim_protect_new_generation(self):
        info_a1 = self.lease.acquire(KEY_A)         # generation T1
        self.clock.advance(31.0)
        # the same instance reclaims KEY_A -> generation T2
        info_a2 = self.lease.acquire(KEY_A)
        self.assertIsNotNone(info_a2)
        self.assertNotEqual(info_a1.owner_token, info_a2.owner_token)

        # Worst case, forced directly (an in-tree cleanup can only run
        # inside the key-lock critical section, so this interleaving is
        # unattainable for real callers — the token-exact guard is the
        # last line of defence): the OLD generation's cleanup arrives
        # AFTER the new generation is registered.
        self.lease._forget(KEY_A, info_a1.owner_token)
        self.lease.renew_owned(KEY_A, info_a1.owner_token)
        self.lease.release_owned(KEY_A, info_a1.owner_token)

        self.assertEqual(_registry(self.lease).get(KEY_A),
                         info_a2.owner_token,
                         "the NEW generation's record must survive")
        holder = self.lease.holder(KEY_A)
        self.assertIsNotNone(holder)
        self.assertEqual(holder.owner_token, info_a2.owner_token)
        self.assertTrue(self.lease.is_owner(KEY_A))
        self.lease.release(KEY_A)
        self.lease.release(KEY_B) if False else None

        # concurrent smoke: a sweep racing a reclaim keeps one record
        self.clock.advance(31.0)
        self.assertIsNotNone(self.lease.acquire(KEY_A))   # T3 (lapsed T2)
        errors: list[BaseException] = []
        start = threading.Barrier(2)

        def sweeps() -> None:
            try:
                start.wait(timeout=30.0)
                self.lease.acquire(KEY_B)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        def reclaims() -> None:
            try:
                start.wait(timeout=30.0)
                self.lease.acquire_within(KEY_A, 5.0)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=fn) for fn in (sweeps, reclaims)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30.0)
        self.assertFalse(errors, f"worker errors: {errors}")
        reg = _registry(self.lease)
        self.assertLessEqual(len(reg), 2)
        if KEY_A in reg:
            self.assertTrue(self.lease.is_owner(KEY_A))
        self.lease.release(KEY_A)
        self.lease.release(KEY_B)

    # OS08: transient move/restore errors — safe recovery -------------
    def test_os08_move_restore_errors_recover_safely(self):
        info_a = self.lease.acquire(KEY_A)
        orig_move = self.lease._move_aside
        fail = {"n": 2}

        def flaky_move(path, tag):
            if fail["n"] > 0:
                fail["n"] -= 1
                return None                    # move did NOT happen
            return orig_move(path, tag)

        self.lease._move_aside = flaky_move
        self.lease.release(KEY_A)              # move error -> keep
        self.lease.release(KEY_A)              # move error -> keep
        self.lease._move_aside = orig_move
        self.assertEqual(_registry(self.lease).get(KEY_A),
                         info_a.owner_token)
        self.assertTrue(self.lease.is_owner(KEY_A))
        self.assertIsNotNone(self.lease.holder(KEY_A))
        self.lease.release(KEY_A)              # recovery
        self.assertIsNone(self.lease.holder(KEY_A))
        self.assertEqual(_registry(self.lease), {})

    # OS09: confirmed absence cleans the registry ---------------------
    def test_os09_confirmed_absence_cleans_registry(self):
        self.lease.acquire(KEY_A)
        path = self.lease._lease_path(KEY_A)
        os.unlink(path)                        # lease file gone (confirmed)
        self.lease.release(KEY_A)
        self.assertNotIn(KEY_A, _registry(self.lease),
                         "a CONFIRMED absence drops the record")
        self.lease.acquire(KEY_B)
        self.lease.release(KEY_B)
        self.assertEqual(_registry(self.lease), {})

    # OS10: confirmed supersession drops only the old token -----------
    def test_os10_confirmed_supersession_drops_old_token_only(self):
        info_a = self.lease.acquire(KEY_A)
        self.clock.advance(31.0)
        foreign = SingleFlightLease(self.state, ttl_s=30.0, clock=self.clock)
        f_info = foreign.acquire(KEY_A)
        self.assertIsNotNone(f_info)

        self.assertFalse(self.lease.renew(KEY_A),
                         "a superseded generation cannot renew")
        self.assertNotIn(KEY_A, _registry(self.lease),
                         "the OLD generation's record is dropped")
        self.assertIn(KEY_A, _registry(foreign),
                      "the NEW generation's record survives")
        holder = self.lease.holder(KEY_A)
        self.assertEqual(holder.owner_token, f_info.owner_token)
        self.assertTrue(foreign.is_owner(KEY_A))
        self.assertTrue(foreign.renew(KEY_A))
        foreign.release(KEY_A)

    # OS11: prolonged errors + many keys — bounded registry -----------
    def test_os11_prolonged_errors_keep_registry_bounded(self):
        keys = [f"OS11|{i}" for i in range(30)]
        for k in keys:
            self.assertIsNotNone(self.lease.acquire(k))
        flaky = _FlakyLock(self.lease, failures=len(keys))
        self.lease._key_lock = flaky
        for k in keys:
            self.lease.release(k)              # every release errors
        self.assertEqual(len(_registry(self.lease)), len(keys))
        self.lease._key_lock = self.lease.__class__._key_lock.__get__(
            self.lease)

        self.clock.advance(31.0)               # every lease lapses
        # five reads fault during the sweep -> those records survive
        saved = {k: self.lease._lease_path(k) for k in keys[:5]}
        orig = self._orig_read
        fail = {"n": len(saved)}

        def flaky_read(p):
            if fail["n"] > 0 and p in saved.values():
                fail["n"] -= 1
                return None, "corrupt"
            return orig(p)

        self.lease._read_lease_state = flaky_read
        self.assertIsNotNone(self.lease.acquire("OS11|fresh1"))
        self.lease._read_lease_state = orig

        reg = _registry(self.lease)
        self.assertLessEqual(len(reg), 6,
                             "registry must stay bounded under faults")
        for k in saved:
            self.assertIn(k, reg,
                          "unverifiable records survive (bounded debt)")
        # the NEXT sweep (healthy reads) drains the remaining debt
        self.assertIsNotNone(self.lease.acquire("OS11|fresh2"))
        reg = _registry(self.lease)
        self.assertLessEqual(len(reg), 2)
        self.assertEqual(
            sorted(reg), sorted(["OS11|fresh1", "OS11|fresh2"]))

    # OS12: the sweep honours the F01 wait budget ---------------------
    def test_os12_sweep_respects_wait_budget(self):
        import time
        keys = [f"OS12|{i}" for i in range(50)]
        for k in keys:
            self.assertIsNotNone(self.lease.acquire(k))
        self.clock.advance(31.0)               # all lapsed -> sweep work

        started = time.monotonic()
        info = self.lease.acquire_within("OS12|new", 0.25)
        elapsed = time.monotonic() - started
        self.assertIsNotNone(info)
        self.assertLessEqual(elapsed, 0.25 + 0.35,
                             f"F01: sweep+acquire must fit the budget "
                             f"({elapsed:.3f}s)")

        # zero budget: no additional waiting at all
        self.clock.advance(31.0)
        started = time.monotonic()
        self.lease.acquire_within("OS12|zero", 0.0)
        elapsed = time.monotonic() - started
        self.assertLessEqual(elapsed, 0.35,
                             f"zero budget must not block ({elapsed:.3f}s)")

    # OS13: concurrent provider fills — no losses, no bad publications -
    def test_os13_concurrent_provider_fills_keep_ownership(self):
        try:
            from tests.test_mdv1_acceptance_arch_v1 import FakeClient
        except ImportError:
            from test_mdv1_acceptance_arch_v1 import FakeClient
        self.clock = FakeClock(start=1_000_000.0)
        lease = SingleFlightLease(self.state, ttl_s=30.0, clock=self.clock)
        client = FakeClient()
        cache = self.make_cache(client, lease=lease, max_wait_s=1.0)

        started = {"A": threading.Event(), "B": threading.Event()}
        go = {"A": threading.Event(), "B": threading.Event()}
        orig_fetch = client.get_klines

        def gated_fetch(symbol, *args, **kwargs):
            payload = orig_fetch(symbol, *args, **kwargs)
            tag = "A" if str(symbol).startswith("BTC") else "B"
            started[tag].set()
            if not go[tag].wait(timeout=30.0):
                raise AssertionError(f"fill {tag} never released")
            return payload

        client.get_klines = gated_fetch
        results: dict[str, object] = {}

        def fill(tag: str, symbol: str) -> None:
            results[tag] = cache.get_closed_klines(
                symbol, "5", 4, decision_cutoff_ms=self.cut())

        threads = {"A": threading.Thread(target=fill, args=("A", "BTCUSDT")),
                   "B": threading.Thread(target=fill, args=("B", "ETHUSDT"))}
        for t in threads.values():
            t.start()
        self.assertTrue(started["A"].wait(timeout=30.0))
        self.assertTrue(started["B"].wait(timeout=30.0))
        go["A"].set()
        go["B"].set()
        for t in threads.values():
            t.join(timeout=30.0)

        self.assertTrue(results["A"].bars)
        self.assertTrue(results["B"].bars)
        self.assertIsNone(lease.holder(KEY_A))
        self.assertIsNone(lease.holder(KEY_B))
        entry_a = cache._store.read_with_reason(KEY_A)[0]
        entry_b = cache._store.read_with_reason(KEY_B)[0]
        self.assertIsNotNone(entry_a, "KEY_A published exactly once")
        self.assertIsNotNone(entry_b, "KEY_B published exactly once")
        self.assertEqual(client.calls["klines"], 2,
                         "no additional REST requests")

    # OS14: real filesystem errors — safe degradation -----------------
    def test_os14_real_filesystem_error_degrades_safely(self):
        info_a = self.lease.acquire(KEY_A)
        path = self.lease._lease_path(KEY_A)
        with open(path, "r", encoding="utf-8") as fh:
            saved = fh.read()
        os.unlink(path)
        os.mkdir(path)                         # REAL fs error on read

        self.lease.release(KEY_A)              # read fails -> keep
        self.assertFalse(self.lease.renew(KEY_A))     # read fails -> keep
        self.assertEqual(_registry(self.lease).get(KEY_A),
                         info_a.owner_token,
                         "a real fs error must not lose the identity")
        self.lease._read_lease_state = self._orig_read

        os.rmdir(path)                         # fault cleared
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(saved)
        self.assertTrue(self.lease.is_owner(KEY_A))
        self.lease.release(KEY_A)              # recovery
        self.assertIsNone(self.lease.holder(KEY_A))
        self.assertEqual(_registry(self.lease), {})

    # OS15: retry release after recovery ------------------------------
    def test_os15_release_retry_after_recovery(self):
        self.lease.acquire(KEY_A)
        flaky = _FlakyLock(self.lease, failures=1)
        self.lease._key_lock = flaky
        self.lease.release(KEY_A)              # transient error
        self.lease._key_lock = self.lease.__class__._key_lock.__get__(
            self.lease)
        self.assertTrue(self.lease.is_owner(KEY_A))
        self.lease.release(KEY_A)              # retry
        self.assertIsNone(self.lease.holder(KEY_A))
        self.assertEqual(_registry(self.lease), {})


if __name__ == "__main__":
    unittest.main()
