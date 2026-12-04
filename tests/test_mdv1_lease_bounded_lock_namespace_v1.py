"""MDV1 lease — bounded lock namespace (PR #350, Codex P2).

Before this fix every key (and therefore every historical range request)
minted ONE permanent ``<sha256(key)[:32]>.lock`` file: retention bounds
the JSON cache entries but never the lock files, so historical requests
created unbounded inodes.  The fix replaces the per-key namespace with
HASH STRIPING over a FIXED set of stable lock files
(``s-00.lock``..``s-63.lock``) plus a ``LOCK_SCHEME`` marker that makes
the old/new algorithm transition fail-closed.

BN01..BN07 (acceptance criteria of
MDV1_LEASE_BOUNDED_LOCK_NAMESPACE_FIX_V1):
  * 1000 unique keys -> bounded lock files (fixed constant);
  * two contenders on one key never hold the lease simultaneously;
  * different keys of one stripe stay fully correct + fenced;
  * generation fencing preserved under striping;
  * old/new lock algorithms never mix silently (coordinated transition).
"""
from __future__ import annotations

import os
import shutil
import threading
import unittest

try:
    from tests.test_mdv1_acceptance_arch_v1 import FakeClock
except ImportError:  # direct unittest run from inside tests/
    from test_mdv1_acceptance_arch_v1 import FakeClock

from app.market_data.mdv1.lease import (
    LOCK_SCHEME_NAME,
    LOCK_SCHEME_STRIPED_V1,
    LOCK_STRIPES,
    LeaseStateError,
    SingleFlightLease,
)

KEY_A = "MDV1|bybit|linear|BTCUSDT|5|closed|latest:4"
KEY_B = "MDV1|bybit|linear|ETHUSDT|5|closed|latest:4"


def _state_dir(name: str) -> str:
    path = os.path.join(os.path.dirname(__file__), ".tmp_mdv1", name)
    shutil.rmtree(path, ignore_errors=True)
    os.makedirs(path, exist_ok=True)
    return path


def _lock_names(state: str) -> list[str]:
    return [n for n in os.listdir(os.path.join(state, "leases"))
            if n.endswith(".lock")]


class TestBoundedLockNamespace(unittest.TestCase):
    """BN01..BN03 — bounded namespace and per-key correctness."""

    def setUp(self) -> None:
        self._state = _state_dir(
            f"bn_{self.__class__.__name__}_{self._testMethodName}")

    def tearDown(self) -> None:
        shutil.rmtree(self._state, ignore_errors=True)

    # BN01: bounded namespace --------------------------------------
    def test_bn01_thousand_keys_use_fixed_lock_namespace(self):
        lease = SingleFlightLease(self._state, ttl_s=30.0)
        for i in range(1000):
            key = f"MDV1|hist|BTCUSDT|range:{i}"
            self.assertIsNotNone(lease.acquire(key),
                                 f"acquire #{i} must succeed")
            lease.release(key)
        names = _lock_names(self._state)
        self.assertLessEqual(
            len(names), LOCK_STRIPES,
            f"1000 keys must not create 1000 lock files: {len(names)}")
        self.assertLess(len(names), 1000)
        # the fixed namespace really is the stripe namespace
        for n in names:
            self.assertRegex(n, r"^s-\d{2}\.lock$")
        marker = os.path.join(self._state, "leases", LOCK_SCHEME_NAME)
        with open(marker, "r", encoding="utf-8") as fh:
            self.assertEqual(fh.read().strip(), LOCK_SCHEME_STRIPED_V1)

    # BN02: two contenders on one key -------------------------------
    def test_bn02_single_key_never_held_by_two_contenders(self):
        a = SingleFlightLease(self._state, ttl_s=30.0)
        b = SingleFlightLease(self._state, ttl_s=30.0)
        holders = {"n": 0, "max": 0}
        guard = threading.Lock()
        errors: list[BaseException] = []
        start = threading.Barrier(2)

        def contend(lease: SingleFlightLease) -> None:
            try:
                for _ in range(30):
                    start.wait(timeout=30.0)
                    info = lease.acquire(KEY_A)
                    if info is not None:
                        with guard:
                            holders["n"] += 1
                            holders["max"] = max(holders["max"],
                                                 holders["n"])
                        self.assertTrue(lease.is_owner(KEY_A))
                        with guard:
                            holders["n"] -= 1
                        lease.release(KEY_A)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=contend, args=(lease,))
                   for lease in (a, b)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60.0)
        self.assertFalse(errors, f"worker errors: {errors}")
        self.assertEqual(holders["max"], 1,
                         "two contenders on one key held the lease "
                         "simultaneously")
        self.assertIsNone(a.holder(KEY_A))
        self.assertIsNone(b.holder(KEY_A))

    # BN03: different keys of one stripe ----------------------------
    def test_bn03_same_stripe_keys_stay_independent(self):
        lease = SingleFlightLease(self._state, ttl_s=30.0)
        # find two distinct keys mapping to ONE stripe
        first: dict[str, str] = {}
        pair: tuple[str, str] | None = None
        for i in range(2000):
            key = f"MDV1|stripe-probe|{i}"
            path = lease._lock_path(key)
            if path in first and first[path] != key:
                pair = (first[path], key)
                break
            first.setdefault(path, key)
        self.assertIsNotNone(pair, "expected a stripe collision")
        k1, k2 = pair  # type: ignore[misc]
        self.assertEqual(lease._lock_path(k1), lease._lock_path(k2))

        info1 = lease.acquire(k1)
        info2 = lease.acquire(k2)
        self.assertIsNotNone(info1, "stripe sharing must not block a "
                             "different key's claim")
        self.assertIsNotNone(info2)
        # both leases are held AT THE SAME TIME and are independent
        self.assertTrue(lease.is_owner(k1))
        self.assertTrue(lease.is_owner(k2))
        h1 = lease.holder(k1)
        h2 = lease.holder(k2)
        self.assertEqual(h1.owner_token, info1.owner_token)
        self.assertEqual(h2.owner_token, info2.owner_token)
        lease.release(k1)
        self.assertIsNone(lease.holder(k1))
        self.assertIsNotNone(lease.holder(k2),
                             "releasing one stripe-mate must not touch "
                             "the other key")
        self.assertTrue(lease.is_owner(k2))
        lease.release(k2)

        # generation fencing across stripe-mates
        clock = FakeClock(start=1_000_000.0)
        x = SingleFlightLease(self._state, ttl_s=30.0, clock=clock)
        old = x.acquire(k1)
        self.assertIsNotNone(old)
        x.acquire(k2)
        clock.advance(31.0)
        foreign = SingleFlightLease(self._state, ttl_s=30.0, clock=clock)
        new = foreign.acquire(k1)          # reclaims k1
        self.assertIsNotNone(new)
        self.assertFalse(x.renew_owned(k1, old.owner_token),
                         "the stale generation is fenced off")
        x.release_owned(k1, old.owner_token)   # must not touch k2
        self.assertTrue(x.is_owner(k2),
                        "a stale teardown of one key must never affect "
                        "its stripe-mate")
        self.assertTrue(foreign.is_owner(k1))
        foreign.release(k1)
        x.release(k2)

    # BN07: generation fencing under striping -----------------------
    def test_bn07_generation_fencing_under_striping(self):
        clock = FakeClock(start=1_000_000.0)
        x = SingleFlightLease(self._state, ttl_s=30.0, clock=clock)
        old = x.acquire(KEY_A)
        self.assertIsNotNone(old)
        clock.advance(31.0)
        y = SingleFlightLease(self._state, ttl_s=30.0, clock=clock)
        new = y.acquire(KEY_A)
        self.assertIsNotNone(new)

        self.assertFalse(x.renew_owned(KEY_A, old.owner_token))
        x.release_owned(KEY_A, old.owner_token)
        holder = x.holder(KEY_A)
        self.assertIsNotNone(holder)
        self.assertEqual(holder.owner_token, new.owner_token,
                         "the successor generation survives every stale "
                         "operation")
        self.assertTrue(y.is_owner(KEY_A))
        with y.publish_fence(KEY_A, new.owner_token) as owned:
            self.assertTrue(owned,
                            "the current generation may publish")
        with y.publish_fence(KEY_A, old.owner_token) as stale_owned:
            self.assertFalse(stale_owned,
                             "a stale generation is fenced off")
        y.release(KEY_A)


class TestLockSchemeTransition(unittest.TestCase):
    """BN04..BN06 — old/new lock algorithms never mix silently."""

    def setUp(self) -> None:
        self._state = _state_dir(
            f"bnt_{self.__class__.__name__}_{self._testMethodName}")
        self._leases = os.path.join(self._state, "leases")

    def tearDown(self) -> None:
        shutil.rmtree(self._state, ignore_errors=True)

    def _plant_legacy_lock(self) -> str:
        os.makedirs(self._leases, exist_ok=True)
        path = os.path.join(self._leases, f"{'0' * 32}.lock")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("")
        return path

    # BN04: unmarked legacy directory -> fail-closed -----------------
    def test_bn04_legacy_directory_is_refused_fail_closed(self):
        self._plant_legacy_lock()
        lease = SingleFlightLease(self._state, ttl_s=30.0)
        with self.assertRaises(LeaseStateError) as ctx:
            lease.acquire(KEY_A)
        self.assertIn("coordinated transition", str(ctx.exception))
        # no silent fallback: neither stripes nor a marker appear
        self.assertFalse(
            [n for n in _lock_names(self._state) if n.startswith("s-")],
            "the striped scheme must not run beside legacy locks")
        self.assertFalse(
            os.path.exists(os.path.join(self._leases, LOCK_SCHEME_NAME)))
        # renew/release fail closed too (no crash, no mutation)
        self.assertFalse(lease.renew(KEY_A))
        lease.release(KEY_A)

    # BN05: coordinated migration + atomic bootstrap -----------------
    def test_bn05_coordinated_migration_and_atomic_bootstrap(self):
        legacy = self._plant_legacy_lock()
        lease = SingleFlightLease(self._state, ttl_s=30.0)
        with self.assertRaises(LeaseStateError):
            lease.acquire(KEY_A)
        # coordinated transition: no old process is running -> the
        # legacy lock file is inert and may be removed
        os.unlink(legacy)
        self.assertIsNotNone(lease.acquire(KEY_A))
        marker = os.path.join(self._leases, LOCK_SCHEME_NAME)
        with open(marker, "r", encoding="utf-8") as fh:
            self.assertEqual(fh.read().strip(), LOCK_SCHEME_STRIPED_V1)
        lease.release(KEY_A)

        # atomic bootstrap under concurrency: many contenders on a
        # FRESH directory all work and exactly one marker exists — and
        # the marker is NEVER observable half-written (the empty-marker
        # window of a naive O_CREAT|O_EXCL bootstrap fail-closes
        # concurrent readers; publication must be atomic)
        fresh = _state_dir(
            f"bnt_{self.__class__.__name__}_{self._testMethodName}_fresh")
        try:
            errors: list[BaseException] = []
            start = threading.Barrier(8)
            stop_watch = threading.Event()
            empty_seen: list[str] = []

            def watch() -> None:
                marker_path = os.path.join(fresh, "leases", LOCK_SCHEME_NAME)
                while not stop_watch.is_set():
                    try:
                        with open(marker_path, "r", encoding="utf-8") as fh:
                            content = fh.read()
                    except OSError:
                        continue
                    if content.strip() == "":
                        empty_seen.append("half-written marker observed")
                        return

            watcher = threading.Thread(target=watch, daemon=True)
            watcher.start()

            def boot(i: int) -> None:
                inst = SingleFlightLease(fresh, ttl_s=30.0)
                try:
                    start.wait(timeout=30.0)
                    self.assertIsNotNone(inst.acquire(f"K{i}"))
                except BaseException as exc:  # noqa: BLE001
                    errors.append(exc)

            threads = [threading.Thread(target=boot, args=(i,))
                       for i in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=60.0)
            stop_watch.set()
            watcher.join(timeout=10.0)
            self.assertFalse(errors, f"bootstrap errors: {errors}")
            self.assertFalse(
                empty_seen,
                "LOCK_SCHEME must be published atomically: readers may "
                "never observe a half-written marker")
            fresh_leases = os.path.join(fresh, "leases")
            markers = [n for n in os.listdir(fresh_leases)
                       if n == LOCK_SCHEME_NAME]
            self.assertEqual(markers, [LOCK_SCHEME_NAME])
            leftovers = [n for n in os.listdir(fresh_leases)
                         if n.startswith(LOCK_SCHEME_NAME + ".tmp")]
            self.assertFalse(leftovers,
                             "published markers must leave no temp files")
            self.assertLessEqual(len(_lock_names(fresh)), LOCK_STRIPES)
        finally:
            shutil.rmtree(fresh, ignore_errors=True)

    # BN06: a rogue legacy artifact makes the striped scheme stop ----
    def test_bn06_rogue_legacy_artifact_is_refused_loudly(self):
        lease = SingleFlightLease(self._state, ttl_s=30.0)
        self.assertIsNotNone(lease.acquire(KEY_A))
        lease.release(KEY_A)
        marker = os.path.join(self._leases, LOCK_SCHEME_NAME)
        self.assertTrue(os.path.exists(marker))

        rogue = self._plant_legacy_lock()     # uncoordinated old process
        with self.assertRaises(LeaseStateError) as ctx:
            lease.acquire(KEY_A)
        self.assertIn("coordinated transition", str(ctx.exception))
        os.unlink(rogue)                      # cleanup restores service
        self.assertIsNotNone(lease.acquire(KEY_A))
        lease.release(KEY_A)


if __name__ == "__main__":
    unittest.main()
