#!/bin/bash

set -euo pipefail

ROOT="/opt/issue373-acceptance/phase08_6"
WORK="$ROOT/work"
PG_BIN="/usr/lib/postgresql/17/bin"
PGDATA="$WORK/pgdata"
PGSOCKET="$WORK/pgsocket"
PYTHON="/opt/issue373-acceptance/20261229T154226Z/work/venv312/bin/python"

PORT=55473
DB="trad_bot_issue373_acceptance"

cd "$ROOT"

exec > >(tee -a "$WORK/logs/permission_acceptance.log") 2>&1

echo "========== ISOLATION GATE =========="

test "$(id -un)" = "issue373accept"
test "$(readlink /proc/self/ns/net)" != "$1"
test "$(ip -o link show | wc -l)" -eq 1
test -z "$(ip route show default)"
test -z "$(ip -6 route show default)"
test ! -S /run/postgresql/.s.PGSQL.5432

echo "ISOLATION_GATE_PASS"

export HOME="$WORK"
export TMPDIR="$WORK/tmp"
export PYTHONPATH="$ROOT"
export PYTHONDONTWRITEBYTECODE=1

export PGHOST="127.0.0.1"
export PGPORT="$PORT"
export PGUSER="postgres"

export TEST_PG_DSN="postgresql://postgres@127.0.0.1:${PORT}/${DB}"

export TEST_DB_HOST="127.0.0.1"
export TEST_DB_PORT="$PORT"
export TEST_DB_NAME="$DB"
export TEST_DB_USER="postgres"
export TEST_DB_PASSWORD=""
export TEST_DB_UNIX_SOCK="$PGSOCKET/.s.PGSQL.$PORT"

cleanup() {
    echo "========== SCRATCH POSTGRESQL CLEANUP =========="

    if "$PG_BIN/pg_ctl" -D "$PGDATA" status >/dev/null 2>&1; then
        "$PG_BIN/pg_ctl" \
            -D "$PGDATA" \
            -m fast \
            -w \
            stop
    fi
}

trap cleanup EXIT

echo "========== INIT SCRATCH CLUSTER =========="

test ! -e "$PGDATA/PG_VERSION"

chmod 700 "$PGDATA" "$PGSOCKET"

"$PG_BIN/initdb" \
    -D "$PGDATA" \
    --username=postgres \
    --encoding=UTF8 \
    --no-locale \
    --auth-local=trust \
    --auth-host=trust

echo "========== START SCRATCH POSTGRESQL =========="

"$PG_BIN/pg_ctl" \
    -D "$PGDATA" \
    -l "$WORK/logs/postgresql.log" \
    -o "-h 127.0.0.1 -p $PORT -k $PGSOCKET -c shared_buffers=128MB -c max_connections=20 -c work_mem=4MB -c jit=off" \
    -w \
    start

"$PG_BIN/createdb" \
    -h "$PGSOCKET" \
    -p "$PORT" \
    -U postgres \
    "$DB"

echo "========== DATABASE IDENTITY =========="

"$PYTHON" - <<'PY'
import os
import pg8000

from app.research.me_inverse_short_non_crypto_prospective_oos_v1.store import parse_dsn

conn = pg8000.connect(**parse_dsn(os.environ["TEST_PG_DSN"]))

try:
    cursor = conn.cursor()

    cursor.execute("""
        SELECT
            current_database(),
            current_user,
            host(inet_server_addr()),
            inet_server_port(),
            current_setting('data_directory')
    """)

    row = cursor.fetchone()

    print(row)

    assert row[0] == "trad_bot_issue373_acceptance"
    assert row[1] == "postgres"
    assert row[2] == "127.0.0.1"
    assert row[3] == 55473
    assert row[4] == (
        "/opt/issue373-acceptance/"
        "phase08_6/work/pgdata"
    )

    print("SCRATCH_DATABASE_IDENTITY_PASS")

finally:
    conn.close()
PY

echo "========== TARGETED PERMISSION ACCEPTANCE =========="

"$PYTHON" -m pytest \
    -q -ra \
    -p no:cacheprovider \
    --junitxml="$WORK/logs/permission_acceptance.xml" \
    tests/test_me_inverse_short_non_crypto_phase08_3_runtime_role_v1.py \
    tests/test_me_inverse_short_non_crypto_phase08_3_acl_verification_v1.py \
    tests/test_me_inverse_short_non_crypto_phase08_3_rollback_safety_v1.py \
    tests/test_me_inverse_short_non_crypto_phase08_1_grafana_reader_acceptance_v1.py \
    tests/test_me_inverse_short_non_crypto_phase08_5_migration_reapply_acl_v1.py

echo "========== JUNIT ACCEPTANCE GATE =========="

"$PYTHON" - <<'PY'
import xml.etree.ElementTree as ET

path = (
    "/opt/issue373-acceptance/phase08_6/"
    "work/logs/permission_acceptance.xml"
)

root = ET.parse(path).getroot()

suites = (
    [root]
    if root.tag == "testsuite"
    else root.findall("testsuite")
)

counts = {
    key: sum(int(s.get(key, 0)) for s in suites)
    for key in ["tests", "failures", "errors", "skipped"]
}

print(counts)

assert counts == {
    "tests": 95,
    "failures": 0,
    "errors": 0,
    "skipped": 0
}

print("TARGETED_PERMISSION_ACCEPTANCE_95_OF_95_PASS")
PY


echo "========== INDEPENDENT MIGRATION REAPPLY PROBE =========="

PROBE_DB="trad_bot_issue373_acl_probe"

"$PG_BIN/createdb" \
    -h "$PGSOCKET" \
    -p "$PORT" \
    -U postgres \
    "$PROBE_DB"

probe_psql() {
    "$PG_BIN/psql" \
        -X \
        -v ON_ERROR_STOP=1 \
        -h "$PGSOCKET" \
        -p "$PORT" \
        -U postgres \
        -d "$PROBE_DB" \
        "$@"
}

probe_psql <<'SQL'

SELECT
    current_database(),
    current_setting('data_directory');

CREATE SCHEMA monitoring;

CREATE TABLE monitoring.api_metric_sec (
    event_second timestamptz,
    unit_name text,
    endpoint text,
    event_kind text,
    result text,
    ret_code text,
    status_code text,
    event_count bigint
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
    has_table_privilege(
        'trad_bot_isnco_oos',
        'research_me_inverse_short_non_crypto_prospective_oos.monitoring_grant_provenance',
        'SELECT'
    ),
    has_table_privilege(
        'trad_bot_isnco_oos',
        'research_me_inverse_short_non_crypto_prospective_oos.monitoring_grant_provenance',
        'INSERT'
    ),
    has_sequence_privilege(
        'trad_bot_isnco_oos',
        pg_get_serial_sequence(
            'research_me_inverse_short_non_crypto_prospective_oos.monitoring_grant_provenance',
            'id'
        ),
        'USAGE'
    );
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

