"""MDV1 regression test — T12: frozen fingerprints unchanged.

Issue #343 hard constraint: "Не изменять frozen fingerprints, guard
configuration, scoring, entry/exit policy".  The MDV1 work adds ONLY
``app/market_data/mdv1/**`` and must leave the frozen ME contour modules
content-identical.  Baselines were captured from the working tree at
implementation time (the in-flight #341 work touches only
``market_data.py`` / ``production_runtime.py``, which are deliberately
NOT in this list).

Hashes are accepted in raw or EOL-normalized (LF) form: a Windows
checkout materializes CRLF for some blobs while the baselines were
captured from a mixed-EOL working tree, and the freeze is about the
CONTENT of the frozen modules, not the checkout's line endings.

ME_RUNTIME_TELEMETRY_EXTENSION_V1 re-baseline (Issue #340, requirement
4.1): ``engine.py`` of both runtimes gained OBSERVATIONAL-ONLY exit
evaluation accounting (``exit_expected_positions`` /
``exit_evaluated_positions`` / ``exit_evaluation_failures`` /
``exit_evaluation_deferred_positions``).  No trading branch changed (see
the replay-equivalence tests).  Only the two ``engine.py`` digests are
re-baselined, and only to their LF-normalized form; ``protocol.py``,
``models.py`` and ``config.py`` keep their ORIGINAL digests — the frozen
protocol fingerprint and freeze timestamps are unchanged by design.

If one of these tests fails, something changed a FROZEN module: stop and
investigate before any merge.
"""
from __future__ import annotations

import hashlib
import os
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

FROZEN_FINGERPRINTS_V1 = {
    "app/paper/me_long_v2_inverse_short_v3/engine.py":
        "a994da3d3ea6b668010c0473a28c9065600d7e7818177bf73188156162f5bc19",
    "app/paper/me_long_v2_inverse_short_v3/protocol.py":
        "dda356605a7ef83667399bfbcefbed7ffa19b33f1b760018b2340d419493d580",
    "app/paper/me_long_v2_inverse_short_v3/models.py":
        "1009aac311669703bcebbb9dea64b71416c3b0b47512047f4ee02b6e87638890",
    "app/paper/me_long_v2_inverse_short_v3/config.py":
        "5bedb3f1a8ace7dedcec5794497d83c6d1d329d36f6143f73b4edf446c40243b",
    "app/paper/me_long_v2_inverse_short_oos2_v2/engine.py":
        "087042509e2c7c9252b24b1fc1d924cb55d8ea1a8c329296aec08c2fad0c73d6",
    "app/paper/me_long_v2_inverse_short_oos2_v2/protocol.py":
        "c443979c86dea7885144e5dc1bb24c7433eac00bf526305fdcf8b8c7d7813109",
    "app/paper/me_long_v2_inverse_short_oos2_v2/models.py":
        "cd0ecdd36cbda9c3e23cc282c8c4ac1619da98d661720dc5669aa5adf1888d90",
    "app/paper/me_long_v2_inverse_short_oos2_v2/config.py":
        "2f2853125ff2693515af567fa2cf8f774a02f8bc7a806d500912b21cc40c4f9b",
}


def sha256_variants(path: str) -> set[str]:
    """Raw and EOL-normalized digests of the file content."""
    with open(path, "rb") as handle:
        data = handle.read()
    return {
        hashlib.sha256(data).hexdigest(),
        hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest(),
    }


class TestFrozenFingerprintsT12(unittest.TestCase):
    def test_frozen_me_modules_unchanged(self):
        for rel, expected in FROZEN_FINGERPRINTS_V1.items():
            path = os.path.join(REPO_ROOT, rel.replace("/", os.sep))
            self.assertTrue(os.path.exists(path), f"missing frozen file {rel}")
            variants = sha256_variants(path)
            self.assertIn(
                expected, variants,
                f"FROZEN FILE CHANGED: {rel}\n"
                f"  expected {expected}\n  actual   {sorted(variants)}")

    def test_mdv1_does_not_import_frozen_engine(self):
        """The cache package must stay decoupled from contour engines."""
        mdv1_dir = os.path.join(REPO_ROOT, "app", "market_data", "mdv1")
        offenders = []
        for name in os.listdir(mdv1_dir):
            if not name.endswith(".py"):
                continue
            with open(os.path.join(mdv1_dir, name), "r",
                      encoding="utf-8") as handle:
                text = handle.read()
            for needle in ("me_long_v2_inverse_short",
                           "paper_runner", "engine.run_cycle"):
                if needle in text:
                    offenders.append((name, needle))
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
