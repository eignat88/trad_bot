#!/bin/bash
# Issue #373 — Phase 08.5 targeted Linux acceptance (F-08-4-001 recheck).
# Updated from run_permission_acceptance_v4.sh (2026-12-29): the targeted
# battery now includes the migration-reapply ACL module, and the re-apply
# probe must return f|f|f after BOTH the first and the second full apply.
#
# Expected:
#   TARGETED_PERMISSION_ACCEPTANCE_95_OF_95_PASS
#   FIRST_APPLY_RUNTIME_ACL=f|f|f
#   REAPPLY_RUNTIME_ACL=f|f|f
#   MIGRATION_REAPPLY_ACL_PASS

set -euo pipefail

ROOT="${ISSUE373_ACCEPTANCE_ROOT:-/opt/issue373-acceptance/$(date -u +%Y%m%dT%H%M%SZ)}"
WORK="$ROOT/work"
PG_BIN="${ISSUE373_PG_BIN:-/usr/lib/postgresql/17/bin}"
PGDATA="$WORK/pgdata"
PGSOCKET="$WORK/pgsocket"
PYTHON="$WORK/venv312/bin/python"

PORT="${ISSUE373_ACCEPTANCE_PORT:-55473}"
DB="trad_bot_issue373_acceptance"

cd "$ROOT"

exec > >(tee -a "$WORK/logs/permission_acceptance.log") 2>&1

echo "========== ISOLATION GATE =========="

test -z "$(ip route show default)"
test -z "$(ip -6 route show default)"

echo "ISOLATION_GATE_PASS"

export HOME="$WORK"
export TMPDIR="$WORK/tmp"
export PYTHONPATH="$ROOT"
export PYTHONDONTWRITEBYTECODE=1

export PGHOST="127.0.0.1"
export PGPORT="$PORT"
export PGUSER="postgres"

export TEST_PG_DSN="postgresql://postgres@127.0.0.1:${PORT}/${DB}"

cleanup() {
    if "$PG_BIN/pg_ctl" -D "$PGDATA" status >/dev/null 2>&1; then
        "$PG_BIN/pg_ctl" -D "$PGDATA" -m fast -w stop
    fi
}
trap cleanup EXIT

echo "========== INIT SCRATCH CLUSTER =========="

test ! -e "$PGDATA/PG_VERSION"
chmod 700 "$PGDATA" "$PGSOCKET"
"$PG_BIN/initdb" -D "$PGDATA" --username=postgres --encoding=UTF8 \
    --no-locale --auth-local=trust --auth-host=trust

"$PG_BIN/pg_ctl" -D "$PGDATA" -l "$WORK/logs/postgresql.log" \
    -o "-h 127.0.0.1 -p $PORT -k $PGSOCKET -c shared_buffers=128MB -c max_connections=20 -c work_mem=4MB -c jit=off" \
    -w start

"$PG_BIN/createdb" -h "$PGSOCKET" -p "$PORT" -U postgres "$DB"

echo "========== CANDIDATE MANIFEST CHECK =========="

"$PYTHON" - "$ROOT" <<'PY'
import csv, hashlib, pathlib, sys
root = pathlib.Path(sys.argv[1])
def sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for c in iter(lambda: fh.read(1 << 20), b""):
            h.update(c)
    return h.hexdigest()
base = root / "reports/me_inverse_short_non_crypto_prospective_oos_v1/phase08_5_migration_reapply_remediation"
data = list(csv.DictReader(open(base / "CANDIDATE_SHA256SUMS.csv", encoding="utf-8-sig")))
bad = [r["file"] for r in data if sha256(root / r["file"]) != r["sha256"]]
assert not bad, f"CANDIDATE_MANIFEST_MISMATCH: {bad}"
print(f"CANDIDATE_MANIFEST_{len(data)}_OF_{len(data)}_PASS")
PY

echo "========== TARGETED PERMISSION ACCEPTANCE =========="

"$PYTHON" -m pytest -q -ra -p no:cacheprovider \
    --junitxml="$WORK/logs/permission_acceptance.xml" \
    tests/test_me_inverse_short_non_crypto_phase08_3_runtime_role_v1.py \
    tests/test_me_inverse_short_non_crypto_phase08_3_acl_verification_v1.py \
    tests/test_me_inverse_short_non_crypto_phase08_3_rollback_safety_v1.py \
    tests/test_me_inverse_short_non_crypto_phase08_1_grafana_reader_acceptance_v1.py \
    tests/test_me_inverse_short_non_crypto_phase08_5_migration_reapply_acl_v1.py

"$PYTHON" - "$WORK/logs/permission_acceptance.xml" <<'PY'
import sys, xml.etree.ElementTree as ET
root = ET.parse(sys.argv[1]).getroot()
suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
counts = {k: sum(int(s.get(k, 0)) for s in suites) for k in ["tests", "failures", "errors", "skipped"]}
print(counts)
assert counts == {"tests": 95, "failures": 0, "errors": 0, "skipped": 0}
print("TARGETED_PERMISSION_ACCEPTANCE_95_OF_95_PASS")
PY

echo "========== INDEPENDENT MIGRATION REAPPLY PROBE =========="

PROBE_DB="trad_bot_issue373_acl_probe"
"$PG_BIN/createdb" -h "$PGSOCKET" -p "$PORT" -U postgres "$PROBE_DB"

probe_psql() {
    "$PG_BIN/psql" -X -v ON_ERROR_STOP=1 -h "$PGSOCKET" -p "$PORT" \
        -U postgres -d "$PROBE_DB" "$@"
}

probe_psql <<'SQL'
CREATE SCHEMA monitoring;
CREATE TABLE monitoring.api_metric_sec (
    event_second timestamptz, unit_name text, endpoint text,
    event_kind text, result text, ret_code text,
    status_code text, event_count bigint
);
SQL

apply_candidate_migrations() {
    for FILE in \
        "$ROOT/sql/migrations/104_me_inverse_short_non_crypto_prospective_oos_v1.sql" \
        "$ROOT/sql/migrations/105_me_inverse_short_non_crypto_prospective_oos_v1_grants.sql" \
        "$ROOT/sql/migrations/106_me_inverse_short_non_crypto_prospective_oos_v1_consumer_ledger.sql" \
        "$ROOT/sql/migrations/107_me_inverse_short_non_crypto_prospective_oos_v1_grafana_monitoring_grants.sql"
    do
        echo "APPLY: $(basename "$FILE")"
        probe_psql -q -f "$FILE"
    done
}

read_provenance_acl() {
    probe_psql -At <<'SQL'
SELECT
    has_table_privilege('trad_bot_isnco_oos',
        'research_me_inverse_short_non_crypto_prospective_oos.monitoring_grant_provenance', 'SELECT'),
    has_table_privilege('trad_bot_isnco_oos',
        'research_me_inverse_short_non_crypto_prospective_oos.monitoring_grant_provenance', 'INSERT'),
    has_sequence_privilege('trad_bot_isnco_oos',
        pg_get_serial_sequence('research_me_inverse_short_non_crypto_prospective_oos.monitoring_grant_provenance', 'id'),
        'USAGE');
SQL
}

echo "========== FIRST MIGRATION APPLY =========="
apply_candidate_migrations
BEFORE=$(read_provenance_acl)
echo "FIRST_APPLY_RUNTIME_ACL=$BEFORE"

echo "========== SECOND MIGRATION APPLY =========="
apply_candidate_migrations
AFTER=$(read_provenance_acl)
echo "REAPPLY_RUNTIME_ACL=$AFTER"

{
    echo "FIRST_APPLY_RUNTIME_ACL=$BEFORE"
    echo "REAPPLY_RUNTIME_ACL=$AFTER"
} | tee "$WORK/logs/migration_reapply_acl.txt"

if [ "$BEFORE" != "f|f|f" ] || [ "$AFTER" != "f|f|f" ]; then
    echo "MIGRATION_REAPPLY_ACL_FAIL"
    exit 1
fi

echo "MIGRATION_REAPPLY_ACL_PASS"
