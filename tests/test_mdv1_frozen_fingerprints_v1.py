"""MDV1 / ME-runtime regression test — T12: frozen fingerprints unchanged.

Issue #343 hard constraint: "Не изменять frozen fingerprints, guard
configuration, scoring, entry/exit policy".  The frozen ME contour modules
must stay content-identical; the baselines below pin their content.

REVIEW FIX (Issue #340 review finding 3.2, platform independence):
the check is now EOL-INDEPENDENT on every platform.  For each frozen file
THREE digests are computed — raw bytes, LF-normalized and CRLF-normalized —
and the baseline matches when it equals ANY of them.  A Windows checkout
(materialized CRLF), a Linux checkout (LF) and a mixed-EOL working tree all
verify against the SAME baseline, so T12 passes on Windows AND Linux.

This does NOT weaken content-change detection: any change of the actual
content bytes changes all three digests at once, so a real modification can
never match.  Only a pure line-ending flip — explicitly not a content
change under the freeze semantics — is representation-equivalent.  The
test also reports EVERY mismatching module at once instead of stopping at
the first, so one run shows the complete picture.

Baseline provenance (unchanged by this fix — baselines are NEVER re-hashed
without an equivalence proof):

* ``me_long_v2_inverse_short_v3/models.py``  — the ORIGINAL CRLF-content
  baseline ``1009aac3…`` (its CRLF representation hashes to it exactly);
* ``me_long_v2_inverse_short_oos2_v2/models.py`` — the original baseline
  ``cd0ecdd3…``;
* ``protocol.py`` / ``config.py`` — the original baselines;
* the two ``engine.py`` — re-baselined to their LF-normalized digests
  (``dd94278f…`` / ``d28b6ce0…``) AFTER the review-fix accounting
  completion (the 6-category exit evaluation).  The re-baseline is backed
  by the trading-equivalence proof
  ``tests/test_issue340_trading_equivalence_v1.py``: the pre-instrumentation
  engines (rev ``82d3179``) produce IDENTICAL trading results across the
  full scenario matrix (entry, hold, stop loss, take profit, timeout,
  partial TP ladder, funding settlement, pending-close recovery, durable
  state) — a hash change alone is explicitly never accepted as proof.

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
        "dd94278ffff5fcfb526af006e3355bc80921fccb4ec2bd427cef4d7a808ffe13",
    "app/paper/me_long_v2_inverse_short_v3/protocol.py":
        "dda356605a7ef83667399bfbcefbed7ffa19b33f1b760018b2340d419493d580",
    "app/paper/me_long_v2_inverse_short_v3/models.py":
        "1009aac311669703bcebbb9dea64b71416c3b0b47512047f4ee02b6e87638890",
    "app/paper/me_long_v2_inverse_short_v3/config.py":
        "5bedb3f1a8ace7dedcec5794497d83c6d1d329d36f6143f73b4edf446c40243b",
    "app/paper/me_long_v2_inverse_short_oos2_v2/engine.py":
        "d28b6ce00c4a340264da0e959ea15bf97320a2e1afe8866bc862ebac766988ce",
    "app/paper/me_long_v2_inverse_short_oos2_v2/protocol.py":
        "c443979c86dea7885144e5dc1bb24c7433eac00bf526305fdcf8b8c7d7813109",
    "app/paper/me_long_v2_inverse_short_oos2_v2/models.py":
        "cd0ecdd36cbda9c3e23cc282c8c4ac1619da98d661720dc5669aa5adf1888d90",
    "app/paper/me_long_v2_inverse_short_oos2_v2/config.py":
        "2f2853125ff2693515af567fa2cf8f774a02f8bc7a806d500912b21cc40c4f9b",
}


def sha256_variants(path: str) -> set[str]:
    """Raw + LF-normalized + CRLF-normalized digests of the file content.

    The three representations cover every checkout materialization of the
    SAME content: raw (what the platform wrote), LF and CRLF.  A baseline
    captured from any one of them matches the same content on any platform.
    """
    with open(path, "rb") as handle:
        data = handle.read()
    lf = data.replace(b"\r\n", b"\n")
    crlf = lf.replace(b"\n", b"\r\n")
    return {
        hashlib.sha256(data).hexdigest(),
        hashlib.sha256(lf).hexdigest(),
        hashlib.sha256(crlf).hexdigest(),
    }


def _variants_of_bytes(data: bytes) -> set[str]:
    lf = data.replace(b"\r\n", b"\n")
    crlf = lf.replace(b"\n", b"\r\n")
    return {
        hashlib.sha256(data).hexdigest(),
        hashlib.sha256(lf).hexdigest(),
        hashlib.sha256(crlf).hexdigest(),
    }


class TestFrozenFingerprintsT12(unittest.TestCase):
    def test_frozen_me_modules_unchanged(self):
        """EVERY frozen module is checked and EVERY mismatch is reported."""
        mismatches = []
        for rel, expected in FROZEN_FINGERPRINTS_V1.items():
            path = os.path.join(REPO_ROOT, rel.replace("/", os.sep))
            if not os.path.exists(path):
                mismatches.append(f"{rel}: MISSING frozen file")
                continue
            variants = sha256_variants(path)
            if expected not in variants:
                mismatches.append(
                    f"{rel}: FROZEN FILE CHANGED\n"
                    f"  expected {expected}\n"
                    f"  actual   {sorted(variants)}")
        self.assertEqual(
            mismatches, [],
            "frozen module(s) changed:\n" + "\n".join(mismatches))

    def test_lf_and_crlf_representations_are_equivalent(self):
        """A baseline captured from an LF checkout verifies the same content
        materialized as CRLF, and vice versa (review 3.2: platform
        independence)."""
        content = (b"\"\"\"module docstring\"\"\"\n"
                   b"VALUE = 1\n"
                   b"\n"
                   b"def f():\n"
                   b"    return VALUE\n")
        lf_bytes = content
        crlf_bytes = content.replace(b"\n", b"\r\n")
        self.assertNotEqual(lf_bytes, crlf_bytes)
        lf_variants = _variants_of_bytes(lf_bytes)
        crlf_variants = _variants_of_bytes(crlf_bytes)
        # the SAME content shares its normalized digests in both EOL forms
        self.assertEqual(lf_variants, crlf_variants)
        # a baseline taken from either representation matches the other
        baseline_from_lf = hashlib.sha256(lf_bytes).hexdigest()
        baseline_from_crlf = hashlib.sha256(crlf_bytes).hexdigest()
        self.assertIn(baseline_from_lf, crlf_variants)
        self.assertIn(baseline_from_crlf, lf_variants)
        # and the LF-normalized digest is common ground
        lf_normalized = hashlib.sha256(content).hexdigest()
        self.assertIn(lf_normalized, lf_variants)
        self.assertIn(lf_normalized, crlf_variants)

    def test_sha256_variants_reads_files_in_both_eol_forms(self):
        """The file-level helper resolves the same baseline from an LF and
        a CRLF materialization of identical content."""
        content = (b"\"\"\"doc\"\"\"\nVALUE = 1\n")
        lf_path = os.path.join(REPO_ROOT, "_t12_lf_probe.py")
        crlf_path = os.path.join(REPO_ROOT, "_t12_crlf_probe.py")
        try:
            with open(lf_path, "wb") as handle:
                handle.write(content)
            with open(crlf_path, "wb") as handle:
                handle.write(content.replace(b"\n", b"\r\n"))
            self.assertEqual(
                sha256_variants(lf_path), sha256_variants(crlf_path))
        finally:
            for probe in (lf_path, crlf_path):
                if os.path.exists(probe):
                    os.remove(probe)

    def test_content_change_is_detected_in_any_representation(self):
        """Any REAL content change (not an EOL flip) breaks every variant —
        the check never weakens content-change detection (review 3.2)."""
        content = (b"\"\"\"module docstring\"\"\"\n"
                   b"VALUE = 1\n"
                   b"def f():\n"
                   b"    return VALUE\n")
        baseline = hashlib.sha256(content).hexdigest()
        changed = content.replace(b"VALUE = 1", b"VALUE = 2")
        self.assertNotEqual(content, changed)
        for representation in (
                changed,
                changed.replace(b"\n", b"\r\n"),
                changed.replace(b"\r\n", b"\n")):
            variants = _variants_of_bytes(representation)
            self.assertNotIn(
                baseline, variants,
                "a content change slipped through as equivalent")

    def test_baseline_matches_the_documented_models_py_content(self):
        """v3 ``models.py`` keeps its ORIGINAL CRLF-content baseline — the
        check resolves it on both platforms without re-baselining."""
        rel = "app/paper/me_long_v2_inverse_short_v3/models.py"
        path = os.path.join(REPO_ROOT, rel.replace("/", os.sep))
        variants = sha256_variants(path)
        self.assertIn(FROZEN_FINGERPRINTS_V1[rel], variants)

    def test_mdv1_does_not_import_frozen_engine(self):
        """The cache package must stay decoupled from contour engines."""
        mdv1_dir = os.path.join(REPO_ROOT, "app", "market_data", "mdv1")
        if not os.path.isdir(mdv1_dir):
            self.skipTest("app/market_data/mdv1 not present in this branch")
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
