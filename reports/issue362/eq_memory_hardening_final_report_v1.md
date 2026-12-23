# Issue #362 — EQ Runtime Memory Hardening V1

## 1. Status

Date: 2026-12-22

Verdict:
IMPLEMENTATION_COMPLETE
LOCAL_VALIDATION_PASS_WITH_KNOWN_BASELINE_FAILURES
READY_FOR_INDEPENDENT_REVIEW

Production deployment: NOT PERFORMED.

## 2. Scope

Service:
trad-bot-me-entry-quality-prospective-oos.service

Production working directory:
/opt/trad_bot_admission_terminal_repair_v1

Branch:
issue-362/entry-quality-memory-hardening-v1

Baseline:
aec997b5aaa7caeda54a36c4a283c66ea691a9b7

Validated implementation:
da0a8be

Integration test commit:
f0a2198

## 3. Production evidence

Observed on 2026-12-22 at 16:15 UTC:

- Runtime uptime: 28 hours 28 minutes.
- RSS: 488084 KiB.
- Anonymous RSS: 474388 KiB.
- MemoryCurrent: 494686208 bytes.
- MemoryMax: infinity.
- Restart count: 0.
- Current cgroup OOM events: 0.
- Host available memory: 2089 MiB.
- Host swap: disabled.

Six EQ source files were verified against baseline
after CRLF-to-LF normalization.

Production RSS attribution remains unconfirmed.
The identified retention paths were verified through
source inspection and synthetic benchmarks.

## 4. Implemented changes

### Patch A — Runtime report retention

Infinite service execution no longer accumulates
cycle reports in an unbounded list.

Finite execution retains its existing report behavior.

### Patch B — Observation retention

Production RuntimeService configures:

- Maximum retained observations: 1024.
- Maximum retained failure messages: 128.

Added cumulative counters for recorded observations,
capacity evictions and capture failures.

Corrected the time-based retention cutoff.

In-memory retention is explicitly distinguished
from durable database persistence.

### Patch C1 — Admission history compaction

Retain up to 1024 recent committed admission
decisions per variant.

Unconfirmed decisions must not be discarded.

Without a durable repository, preserve full history.

Maintain cumulative decision counts after compaction.

### Patch C2 — Exact persisted decision index

Replace individual persisted decision keys with
inclusive, disjoint attempt-number ranges.

Preserve exact membership, including:

- Duplicate keys.
- Missing attempts.
- Out-of-order insertion.
- Variant isolation.
- Source-event isolation.

No probabilistic membership structure is introduced.

### Patch D1 — Compact recovery

Validate the complete persisted admission history.

Materialize only recent retained AdmissionRecord
objects in compact runtime recovery.

Preserve exact persisted decision membership
and authoritative recovery checks.

Keep the legacy full recovery interface available.

## 5. Benchmark evidence

All measurements below are synthetic Python
allocation measurements, not production RSS.

### Observation retention

30000 observations:

- Baseline: 72.590 MiB.
- Patched: 2.479 MiB.
- Reduction: approximately 96.58%.

At 100000 observations:

- Retained rows: 1024.
- Capacity evictions: 98976.
- Current memory: 2.486 MiB.
- Peak memory: 2.497 MiB.

### Persisted decision index

Production-shaped dataset:

- Decision keys: 44399.
- Compressed ranges: 1400.
- Baseline heap: 4.710 MiB.
- Compressed heap: 0.338 MiB.
- Reduction: 92.83%.

Stress dataset:

- Decision keys: 280000.
- Compressed ranges: 1400.
- Baseline heap: 25.090 MiB.
- Compressed heap: 0.338 MiB.
- Reduction: 98.65%.

Fragmented dataset:

- Reduction: 37.59%.

The benchmark also demonstrates an insertion-time
overhead compared with Python set membership storage.

### Compact recovery

18000 admissions:

- Baseline additional peak: 4.524 MiB.
- Compact additional peak: 0.373 MiB.
- Reduction: 91.75%.

100000 admissions:

- Baseline additional peak: 24.533 MiB.
- Compact additional peak: 0.373 MiB.
- Reduction: 98.48%.

Raw SQL admission rows remain materialized in memory.
Their memory consumption is not bounded by D1.

## 6. PostgreSQL validation

PostgreSQL 17 dedicated local test cluster.

Host: 127.0.0.1
Port: 55455

The cluster data directory was verified before
the corrected regression runs.

Existing persistence and admission-terminal-state
test suite: 41 passed.

Dedicated compact recovery PostgreSQL test: 1 passed.

Validated exact history, missing attempt membership
and retained decisions without deleting admission
history from the database.

## 7. Comparative regression

| Metric | Baseline | Candidate |
|---|---:|---:|
| Test files | 60 | 66 |
| Total tests | 1205 | 1231 |
| Passed | 1154 | 1180 |
| Failed | 1 | 1 |
| Skipped | 50 | 50 |
| Duration, seconds | 51.01 | 52.05 |

Exact JUnit testcase comparison:

- Common tests: 1205.
- Added tests: 26.
- Removed tests: 0.
- Changed common test outcomes: 0.
- New tests passed: 26.

Result:
REGRESSION_COMPARISON: PASS.

This is a comparative pass, not an all-green result.

## 8. Known baseline failures

### H2 migration purity

Test:
test_no_sql_migration_for_h2

Migration 097 is not included in the existing
test whitelist.

Identical failure reproduced on baseline and candidate.

### H1E concurrent redelivery

Test:
test_concurrent_redelivery_is_exactly_once

Exception:
UniqueViolation, uq_h1e_event_identity.

Repeated isolated executions:

- Baseline: 3 passed, 2 failed.
- Candidate: 1 passed, 4 failed.

The failure exists on baseline.

The sample size is insufficient to establish
a statistically meaningful difference between versions.

Neither H1E nor H2 is modified by this implementation.
Separate follow-up investigation is recommended.

## 9. Test environment incident

The initial broad regression allowed the H1E fixture
to use its default local PostgreSQL port 5432.

That run is excluded from authoritative comparative
acceptance evidence.

The fixture manages a named scratch database.
Potential pre-existing scratch database loss was
not independently ruled out.

Subsequent validation explicitly redirected H1E
to the dedicated PostgreSQL cluster on port 55455.

## 10. Preserved contracts

No intentional changes to:

- Trading strategy parameters.
- Frozen protocol fingerprint.
- Entry and exit decision rules.
- Position accounting.
- Virtual balance accounting.
- Durable admission history.
- Database schema or migrations.

Existing terminal-state repair behavior from
Issue #359 must remain intact.

Independent review must verify these claims.

## 11. Residual risks

- D1 does not bound raw SQL recovery rows.
- Exact decision-index ranges may grow with unique
  events and fragmented attempt sequences.
- Unconfirmed admission history may grow during
  persistence failures.
- Historical source, terminal and position state
  may still grow.
- No global EQ process memory ceiling is established.
- Production RSS stabilization remains unverified.

Streaming recovery (D2) is deferred pending review
and production monitoring.

## 12. Deployment boundaries

This branch covers EQ-specific memory hardening.

The EQ api_telemetry.py compatibility patch from
the earlier Issue #362 investigation is separate
and requires its own deployment compatibility check.

Do not copy the V3 telemetry file into EQ blindly.

V3 telemetry deployment and OOS2 V2 rollout remain
separate Issue #362 workstreams.

Production deployment requires explicit approval.

## 13. Implementation commits

- 1dcacef — runtime reports and observations.
- c0c2176 — committed admission compaction.
- 9ad96ee — exact compressed decision index.
- da0a8be — compact recovery.
- f0a2198 — PostgreSQL integration validation.

## 14. Final acceptance

Implementation: COMPLETE.
Local benchmarks: PASS.
PostgreSQL validation: PASS.
Comparative regression: PASS with baseline failures.
Independent review: PENDING.
CI: PENDING.
Production deployment: NOT PERFORMED.
Production monitoring: PENDING.

Issue #362 must remain open until all affected
production services complete acceptance.