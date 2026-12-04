"""MDV1 lease — release failure recovery tests (Issue #331, MK-S04).

Regression: ``release_owned()`` called ``_forget(key, owner_token)``
unconditionally in ``finally`` — including when the release never
completed (a transient ``LeaseStateError`` while taking the key lock).
The ownership bookkeeping was dropped while the lease was still ours, so
the documented retry path (``release(key)`` again after the transient
failure cleared) became a no-op: LEASE_AFTER_ERROR=PRESENT,
OWNERSHIP_AFTER_ERROR=LOST, RETRY_RELEASE=FAIL.

The fix classifies release outcomes:
  * RELEASED / ALREADY_GONE / CONFIRMED_LOST -> bookkeeping dropped;
  * INDETERMINATE (lock unavailable, read error, move not completed)
    -> bookkeeping KEPT, nothing touched, safe retry possible.

RF01..RF10 (acceptance table of MDV1_LEASE_RELEASE_FAILURE_RECOVERY_V1).
All tests are deterministic: transient failures are injected through
instance-level hooks and always removed before the retry.
"""
from __future__ import annotations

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


class _FlakyLock:
    """Instance hook: raise ``LeaseStateError`` for the first N lock calls."""

    def __init__(self, lease: SingleFlightLease, failures: int) -> None:
        self._lease = lease
        self._orig = lease._key_lock
        self.remaining = failures
        self.calls = 0

    def __call__(self, key: str, timeout_s: float | None = None):
        self.calls += 1
        if self.remaining > 0:
            self.remaining -= 1
            raise LeaseStateError("transient key-lock failure (injected)")
        return self._orig(key, timeout_s=timeout_s)


def _registry(lease: SingleFlightLease) -> dict[str, str]:
    reg = getattr(lease, "_owned", None)
    if reg is None:
        return {}
    with lease._owned_lock:
        return dict(reg)


class TestReleaseFailureRecovery(ArchTestBase):
    """RF01..RF10 — release failure recovery and ownership lifecycle."""

    def setUp(self) -> None:
        super().setUp()
        self.clock = FakeClock(start=1_000_000.0)
        self.lease = SingleFlightLease(self.state, ttl_s=30.0,
                                       clock=self.clock)

    # RF01 + RF02: the exact MK-S04 replay -----------------------------
    def test_rf01_rf02_transient_lock_error_keeps_release_retryable(self):
        info = self.lease.acquire(KEY_A)
        self.assertIsNotNone(info)
        flaky = _FlakyLock(self.lease, failures=1)
        self.lease._key_lock = flaky

        self.lease.release(KEY_A)                    # transient error
        self.assertEqual(flaky.remaining, 0, "the error must have fired")
        # RF01: after the error BOTH the lease and the ownership survive
        holder = self.lease.holder(KEY_A)
        self.assertIsNotNone(holder, "LEASE_AFTER_ERROR=PRESENT")
        self.assertEqual(holder.owner_token, info.owner_token)
        self.assertTrue(self.lease.is_owner(KEY_A),
                        "OWNERSHIP_AFTER_ERROR=KEPT (retry must be possible)")
        self.assertEqual(_registry(self.lease).get(KEY_A), info.owner_token)

        self.lease.release(KEY_A)                    # retry after recovery
        # RF02: the retry really releases
        self.assertIsNone(self.lease.holder(KEY_A), "RETRY_RELEASE=PASS")
        self.assertFalse(self.lease.is_owner(KEY_A))
        self.assertNotIn(KEY_A, _registry(self.lease),
                         "confirmed release drains the bookkeeping")

    # RF03: several sequential errors ----------------------------------
    def test_rf03_sequential_errors_do_not_lose_ownership(self):
        info = self.lease.acquire(KEY_A)
        flaky = _FlakyLock(self.lease, failures=3)
        self.lease._key_lock = flaky
        for attempt in range(3):
            self.lease.release(KEY_A)
            self.assertTrue(self.lease.is_owner(KEY_A),
                            f"attempt {attempt}: ownership must survive")
            self.assertEqual(_registry(self.lease).get(KEY_A),
                             info.owner_token)
            self.assertIsNotNone(self.lease.holder(KEY_A))
        self.lease.release(KEY_A)                    # 4th: lock works
        self.assertIsNone(self.lease.holder(KEY_A))
        self.assertNotIn(KEY_A, _registry(self.lease))

    # RF04: a foreign reclaim between the attempts ---------------------
    def test_rf04_reclaim_between_attempts_keeps_new_owner_safe(self):
        info = self.lease.acquire(KEY_A)
        flaky = _FlakyLock(self.lease, failures=1)
        self.lease._key_lock = flaky
        self.lease.release(KEY_A)                    # error -> retry pending
        self.lease._key_lock = self.lease.__class__._key_lock.__get__(
            self.lease)

        self.clock.advance(31.0)                     # our generation lapses
        foreign = SingleFlightLease(self.state, ttl_s=30.0, clock=self.clock)
        f_info = foreign.acquire(KEY_A)
        self.assertIsNotNone(f_info)
        self.assertNotEqual(f_info.owner_token, info.owner_token)

        self.lease.release(KEY_A)                    # stale retry
        holder = self.lease.holder(KEY_A)
        self.assertIsNotNone(holder, "the NEW owner's lease must survive")
        self.assertEqual(holder.owner_token, f_info.owner_token)
        self.assertFalse(self.lease.is_owner(KEY_A))
        self.assertNotIn(KEY_A, _registry(self.lease),
                         "confirmed loss drops OUR bookkeeping only")
        self.assertTrue(foreign.is_owner(KEY_A))
        self.assertIn(KEY_A, _registry(foreign))

    # RF05: reclaim by the SAME instance between the attempts -----------
    def test_rf05_same_instance_reclaim_keeps_new_generation(self):
        info1 = self.lease.acquire(KEY_A)
        flaky = _FlakyLock(self.lease, failures=1)
        self.lease._key_lock = flaky
        self.lease.release(KEY_A)                    # error -> retry pending
        self.lease._key_lock = self.lease.__class__._key_lock.__get__(
            self.lease)

        self.clock.advance(31.0)
        info2 = self.lease.acquire(KEY_A)            # NEW generation
        self.assertNotEqual(info1.owner_token, info2.owner_token)
        self.assertEqual(_registry(self.lease).get(KEY_A),
                         info2.owner_token)

        # the PENDING retry of the failed gen-1 release arrives late:
        # generation-scoped, exactly like the original release_owned call
        self.lease.release_owned(KEY_A, info1.owner_token)
        holder = self.lease.holder(KEY_A)
        self.assertIsNotNone(holder,
                             "the NEW generation's lease must survive")
        self.assertEqual(holder.owner_token, info2.owner_token)
        self.assertEqual(_registry(self.lease).get(KEY_A),
                         info2.owner_token,
                         "the new generation's bookkeeping must survive")
        self.assertTrue(self.lease.is_owner(KEY_A))
        self.lease.release(KEY_A)                    # clean teardown
        self.assertIsNone(self.lease.holder(KEY_A))

    # RF06: release error of A never touches B --------------------------
    def test_rf06_release_error_of_a_does_not_touch_b(self):
        self.lease.acquire(KEY_A)
        info_b = self.lease.acquire(KEY_B)
        flaky = _FlakyLock(self.lease, failures=1)
        self.lease._key_lock = flaky
        self.lease.release(KEY_A)                    # transient error
        self.lease._key_lock = self.lease.__class__._key_lock.__get__(
            self.lease)

        self.assertTrue(self.lease.is_owner(KEY_B))
        self.assertEqual(self.lease.holder(KEY_B).owner_token,
                         info_b.owner_token)
        self.lease.release(KEY_B)                    # B releases normally
        self.assertIsNone(self.lease.holder(KEY_B))
        self.assertTrue(self.lease.is_owner(KEY_A))
        self.lease.release(KEY_A)
        self.assertIsNone(self.lease.holder(KEY_A))

    # RF07: successful release clears the registry ----------------------
    def test_rf07_successful_release_clears_registry(self):
        self.lease.acquire(KEY_A)
        self.lease.acquire(KEY_B)
        self.assertEqual(len(_registry(self.lease)), 2)
        self.lease.release(KEY_A)
        self.lease.release(KEY_B)
        self.assertEqual(_registry(self.lease), {})
        # a clean acquire/release cycle works afterwards
        self.assertIsNotNone(self.lease.acquire(KEY_A))
        self.lease.release(KEY_A)
        self.assertEqual(_registry(self.lease), {})

    # RF08: expiry after failed releases must bound the registry --------
    def test_rf08_expiry_after_failed_releases_bounds_registry(self):
        keys = [f"RF08|{i}" for i in range(50)]
        for k in keys:
            self.assertIsNotNone(self.lease.acquire(k))
        flaky = _FlakyLock(self.lease, failures=len(keys))
        self.lease._key_lock = flaky
        for k in keys:
            self.lease.release(k)                    # every one errors
        reg = _registry(self.lease)
        self.assertEqual(len(reg), len(keys),
                         "indeterminate releases keep their bookkeeping")
        self.clock.advance(31.0)                     # every lease lapses
        # one new claim sweeps the lapsed entries (bounded memory)
        self.assertIsNotNone(self.lease.acquire("RF08|fresh"))
        reg = _registry(self.lease)
        self.assertLessEqual(len(reg), 1,
                             "lapsed generations must be swept")
        self.assertEqual(list(reg), ["RF08|fresh"])
        self.lease.release("RF08|fresh")
        self.assertEqual(_registry(self.lease), {})

    # RF09: read/move errors never lose the identity --------------------
    def test_rf09_read_and_move_errors_keep_identity(self):
        info = self.lease.acquire(KEY_A)

        # (a) transient READ error (corrupt state) during release
        orig_read = self.lease._read_lease_state
        fail = {"n": 1}

        def flaky_read(path):
            if fail["n"] > 0:
                fail["n"] -= 1
                return None, "corrupt"
            return orig_read(path)

        self.lease._read_lease_state = flaky_read
        self.lease.release(KEY_A)
        self.lease._read_lease_state = orig_read
        self.assertTrue(self.lease.is_owner(KEY_A),
                        "a read error must never drop the identity")
        self.assertEqual(_registry(self.lease).get(KEY_A), info.owner_token)
        self.assertIsNotNone(self.lease.holder(KEY_A))

        # (b) transient MOVE error (file still in place) during release
        orig_move = self.lease._move_aside
        move_fail = {"n": 1}

        def flaky_move(path, tag):
            if move_fail["n"] > 0:
                move_fail["n"] -= 1
                return None                    # move did NOT happen
            return orig_move(path, tag)

        self.lease._move_aside = flaky_move
        self.lease.release(KEY_A)
        self.lease._move_aside = orig_move
        self.assertTrue(self.lease.is_owner(KEY_A),
                        "a move error must never drop the identity")
        self.assertEqual(_registry(self.lease).get(KEY_A), info.owner_token)
        self.assertIsNotNone(self.lease.holder(KEY_A))

        # recovery: the retries release cleanly
        self.lease.release(KEY_A)
        self.assertIsNone(self.lease.holder(KEY_A))
        self.assertEqual(_registry(self.lease), {})

    # RF10: concurrent renew/release/reclaim keeps the invariants --------
    def test_rf10_concurrent_renew_release_reclaim_invariants(self):
        info = self.lease.acquire(KEY_A)
        errors: list[BaseException] = []
        renew_results: list[bool] = []
        start = threading.Barrier(3)

        def renews() -> None:
            try:
                start.wait(timeout=30.0)
                for _ in range(20):
                    renew_results.append(self.lease.renew(KEY_A))
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        def releases() -> None:
            try:
                start.wait(timeout=30.0)
                self.lease.release(KEY_A)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        def reclaim() -> None:
            try:
                start.wait(timeout=30.0)
                # lapsed-generation reclaim by another instance
                clock2 = FakeClock(start=self.clock() + 31.0)
                other = SingleFlightLease(self.state, ttl_s=30.0,
                                          clock=clock2)
                other.acquire(KEY_A)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=fn)
                   for fn in (renews, releases, reclaim)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30.0)
        self.assertFalse(errors, f"worker errors: {errors}")
        # invariants: at most ONE bookkeeping entry for the key and its
        # token is always the one matching the recorded claim, never two
        reg = _registry(self.lease)
        self.assertLessEqual(len(reg), 1)
        for key, token in reg.items():
            self.assertEqual(key, KEY_A)
            self.assertEqual(token, info.owner_token)
        # plain operations stay safe under every interleaving
        self.lease.release(KEY_A)          # idempotent teardown
        self.assertLessEqual(len(_registry(self.lease)), 1)


if __name__ == "__main__":
    unittest.main()
