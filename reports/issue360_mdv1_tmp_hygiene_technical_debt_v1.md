# Issue #360 — Technical debt: MDV1 suite leaves `tests/.tmp*` behind

**Status:** OPEN — tracked separately, deliberately NOT fixed inside
Issue #360 (scope guard: unrelated suite, unrelated contract).
**Raised by:** independent code review of Issue #360 (P3-4).
**Affected gate:** `tests/test_htf_baseline_short_phase2_isolation_v1.py::test_new_files_are_confined_to_phase2_surface`.

## Symptom

Running the `tests/test_mdv1_*` suites leaves temporary directories in
the repository working tree:

- `tests/.tmp_mdv1/` (mdv1 lease suites)
- `tests/.tmp/` (other legacy suites)

On the **next** full-suite run the Phase-2 confinement gate fails:

```
FAILED tests/test_htf_baseline_short_phase2_isolation_v1.py::test_new_files_are_confined_to_phase2_surface
E     assert unexpected == []
E       Extra items in the set difference:
E       {'tests/.tmp_mdv1'}
```

The assertion message shows `.tmp_mdv1` as the ONLY unexpected path —
the failure is a leftover-hygiene artifact, not a scope violation.

## Reproduction (captured during Issue #360 review)

1. Full-suite run N → mdv1 suites execute → `tests/.tmp_mdv1/` remains.
2. Full-suite run N+1 (no cleanup) →
   `test_new_files_are_confined_to_phase2_surface` **FAILS**.
3. `Remove-Item tests/.tmp*` → the same gate **PASSES** (verified:
   targeted 319-test regression went 318+1 → **319/319** after cleanup).

The gate runs alphabetically **before** `test_mdv1_*`, so a *single*
run in a fresh checkout passes; only consecutive runs without cleanup
are affected. The failure occurred in the Issue #360 baseline run as
well (pre-existing, reproduced on pristine `HEAD`), which is why it is
classified `PRE-EXISTING` in the Issue #360 regression tables.

## Why it is not fixed in Issue #360

- The mdv1 lease/reclaim suites are unrelated to
  `app/research/me_upstream_source_v1/` and to scanner capture;
- Issue #360 explicitly forbids unrelated test changes;
- A one-line "fix" that allowlists `.tmp_mdv1` in the gate would hide
  the leak instead of removing it.

## Proposed remediation (owning issue)

Preferred, in order:

1. Replace repo-relative `Path(__file__).parent / ".tmp_mdv1"` with the
   pytest `tmp_path` fixture (auto-cleaned, outside the repo tree);
2. or wrap every creation in `try/finally` + `shutil.rmtree`;
3. never register `.tmp*` directories in the Phase-2 allowlists.

## Acceptance criteria for the debt issue

1. Two consecutive full-suite runs leave `git status --porcelain`
   without any `?? tests/.tmp*` entries.
2. `test_new_files_are_confined_to_phase2_surface` passes on run 2
   without manual cleanup.
3. No assertion in the confinement gate is weakened.
