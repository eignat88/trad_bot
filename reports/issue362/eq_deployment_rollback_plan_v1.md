# Issue #362 — EQ Deployment and Rollback Plan V1

## 1. Status

Date: 2026-12-22

Status: PLAN_ONLY

Production deployment is not authorized by this document.

Implementation reference: f0a2198
Technical report: 371d0b5

## 2. Target service

Unit:
trad-bot-me-entry-quality-prospective-oos.service

Working directory:
/opt/trad_bot_admission_terminal_repair_v1

Database:
trad_bot

Schema:
research_me_entry_quality_prospective_oos

## 3. Deployment scope

Modified Python modules:

- runtime_service.py
- observation_capture.py
- persistence.py

New Python module:

- decision_index.py

Package directory:
app/research/me_entry_quality_prospective_oos_v1/

No database migrations are planned.

The separately developed EQ-compatible api_telemetry
patch is outside this deployment artifact.

Its compatibility and deployment must be evaluated
separately.

Do not deploy the V3 telemetry module into EQ directly.

## 4. Prerequisites

Required before production deployment:

- Independent review completed.
- No unresolved BLOCKER or MAJOR findings.
- Pull request reviewed.
- Relevant CI checks accepted.
- Known baseline failures documented.
- Final deployment commit identified.
- Production source parity confirmed.
- Deployment artifact SHA256 manifest verified.
- Database audit scripts prepared.
- Rollback artifacts prepared.
- Explicit deployment approval received.

Any failed prerequisite results in NO_GO.

## 5. Production preflight

Collect:

- UTC timestamp.
- Service status.
- MainPID.
- Service uptime.
- Restart count.
- RSS and anonymous RSS.
- MemoryCurrent and MemoryMax.
- Cgroup memory.events.
- Host available memory.
- Disk availability.
- Recent service warnings and errors.
- Kernel OOM records.

Verify the production working directory.

Verify existing source hashes against the approved
baseline (pinned canonical LF manifest: section 16)
after CRLF-to-LF normalization.

Unexpected source differences result in NO_GO.

Inspect service configuration without modifying it.

Do not restart unrelated services.

## 6. Database baseline

Use read-only PostgreSQL transactions.

Capture per-variant:

- Position counts by status.
- Open positions.
- Closed positions.
- Virtual balances.
- Admission decisions by status.
- Terminal-event states.
- Execution observation counts.
- Exit-evaluation cursors.
- Funding settlement totals.
- Protocol fingerprint where applicable.

Repeat relevant Issue #359 integrity checks.

Store audit timestamps separately from comparison data.

The database must not be modified by deployment
or rollback scripts.

## 7. Backup

Create a timestamped backup directory under:

/var/backups/trad_bot_362/

Preserve:

- Existing application source.
- Original affected files.
- File ownership and permissions.
- Original source SHA256 manifest.
- Service configuration snapshot.
- Database baseline audit.
- Service baseline metrics.
- Deployment artifact manifest.

Record whether decision_index.py existed before
deployment.

Any backup or manifest verification failure
results in NO_GO.

## 8. Controlled deployment

Execute only after explicit GO.

1. Prepare and validate artifacts before downtime.
2. Stop only the target EQ service.
3. Verify that the previous process has stopped.
4. Capture stopped-state database reconciliation.
5. Install the three modified Python modules.
6. Install the new decision_index.py module.
7. Preserve required file permissions and ownership.
8. Verify installed SHA256 hashes against the
   canonical LF manifest (section 16). The installed
   files must be canonical LF and hash-identical.
9. Validate Python syntax and compatible imports.
10. Start the target EQ service.
11. Verify the new MainPID and start timestamp.
12. Confirm successful recovery.
13. Confirm normal service cycles.

Do not change:

- Trading parameters.
- Frozen protocol configuration.
- Systemd memory limits.
- PostgreSQL schema.
- Admission history.
- Position state.
- Historical observations.

## 9. Immediate acceptance

Verify:

- Service active.
- Successful state recovery.
- No startup exceptions.
- No new restart loop.
- No new OOM events.
- No recovery conflicts introduced.
- No duplicate economic entry.
- No contradictory terminal state.
- Position monitoring continues.
- Exit evaluation continues.
- Observation persistence continues.
- Virtual balances remain consistent.
- Protocol fingerprint remains unchanged.

Retained committed decisions must be bounded by
the configured recent history limit.

Unconfirmed decisions must not be discarded
to satisfy a memory target.

Observation retention and durable database history
must remain independent.

## 10. Database reconciliation

Compare stopped-state and post-start audits.

Expected differences may include legitimate new
runtime activity after startup.

Explain each material difference.

Existing economic records must not disappear.

Do not require byte-identical snapshots when valid
new admissions, exits or settlements have occurred.

Unexplained economic discrepancies result in NO_GO
for continued acceptance and require investigation.

## 11. Monitoring schedule

T+5 minutes:
Startup and recovery acceptance.

T+15 minutes:
Cycle continuity and database reconciliation.

T+1 hour:
Initial memory behavior.

T+6 hours:
Memory trend and operational continuity.

T+24 hours:
Extended operational validation.

T+48 hours:
Initial production acceptance.

T+7 days:
Memory growth and stability assessment.

T+14 days:
Longer-term memory trend assessment if required.

Record:

- RSS.
- Anonymous RSS.
- Peak RSS.
- MemoryCurrent.
- Restart counts.
- OOM events.
- Host memory availability.
- Runtime cycle continuity.
- Database persistence activity.
- PostgreSQL execution-observation relation
  size and row growth.

A low startup RSS alone is not evidence that
the memory-growth problem has been resolved.

Evaluate the memory trend against observed workload,
uptime and the pre-deployment baseline.

health.disk.estimated_bytes and
health.disk.within_bound describe retained
in-memory observations only. They are not
durable PostgreSQL storage indicators and must
not be used as evidence of database retention
or disk safety. Production monitoring must
measure the actual execution-observation
relation size and row growth separately.

## 12. Rollback triggers

Investigate or initiate rollback when applicable:

- Startup failure.
- Recovery failure.
- Unexplained accounting discrepancy.
- Contradictory terminal state.
- Duplicate economic entry.
- Observation persistence regression.
- Exit processing regression.
- Repeated unexpected restarts.
- New OOM conditions.
- Sustained unexplained memory growth.

Rollback decisions must consider current service
and database integrity.

If durable state is inconsistent, stop the affected
service and investigate before restarting either
application version.

## 13. Rollback procedure

1. Stop the target EQ service.
2. Preserve failure evidence and deployed hashes.
3. Restore the exact previous affected files.
4. Remove decision_index.py only if it was absent
   before deployment and is not required by other code.
5. Restore original ownership and permissions.
6. Verify original SHA256 hashes.
7. Verify compatibility with current durable state.
8. Start the original service only when safe.
9. Verify recovery and operational continuity.
10. Repeat database reconciliation.

Do not automatically restore an older database
snapshot over valid research data.

No database rollback or historical deletion is
authorized by this plan.

## 14. Final acceptance criteria

- Independent review accepted.
- Controlled deployment completed.
- Database integrity verified.
- No new functional regression.
- Observation persistence preserved.
- No deployment-related restart loop.
- No deployment-related OOM.
- Memory trend assessed over monitoring window.
- Residual risks documented.
- Rollback artifacts retained.

Final verdict must be based on measured production
evidence rather than synthetic benchmarks alone.

## 15. Issue-level boundaries

EQ deployment is one workstream of Issue #362.

Remaining workstreams include:

- V3 telemetry monitoring.
- OOS2 V2 telemetry rollout and acceptance.
- EQ telemetry compatibility patch.
- EQ runtime memory hardening acceptance.

Do not close Issue #362 until all required
workstreams are accepted or explicitly deferred.

## 16. Reviewed artifact hash manifest (IR-01)

Reviewed artifact reference (Git commit):

319d8bfc04f0a9c377be2cd3f763cf1acd0bed6d

Canonical artifact format: LF line endings.

Expected hash source: the Git blob objects of the
reviewed commit above. The deployment artifact,
the working tree and the installed files are all
verified against these hashes — never against a
copy of the artifact being installed.

| File (app/research/me_entry_quality_prospective_oos_v1/) | Canonical LF SHA256 |
|---|---|
| runtime_service.py | 3d57eace66ac8bf478beeb5428ef6cf341baeac404d525bc026f5e0240bfa03d |
| observation_capture.py | d512846891d40037ae9ef6099d1de89a51dd5000b550f2cef919a43cca799c7f |
| persistence.py | d218e7b42b64ebd51a6ba4da1438a93c4853e3e99fdb2820cdf64956be86ce22 |
| decision_index.py | 2f9252bafd503c398dd52ff123d681f7489b2683f0ea7c81b61ddd505903e3c6 |

Hashing rules:

- Production baseline files may be normalized
  CRLF-to-LF for source-parity comparison only.
- Backup files retain their original raw bytes;
  record the RAW SHA256 of each backed-up file so
  the restore step can prove byte-exact recovery.
- Installed canonical LF artifacts must pass exact
  SHA256 verification against the table above
  (raw bytes of the installed file, no normalization
  tolerance on the target).
- Any unexpected source difference — missing file,
  hash mismatch, non-LF content, or an unexpected
  extra module — results in NO_GO.

Repeatable verification:

    python scripts/issue362_eq_artifact_hash_verify_v1.py
    python scripts/issue362_eq_artifact_hash_verify_v1.py \
        --installed-dir <package directory on target>

Exit code 0 = PASS, 2 = NO_GO.