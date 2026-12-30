#!/bin/bash

set -euo pipefail

ROOT="/opt/issue373-acceptance/phase08_6"
WORK="$ROOT/work"

ORDER="${2:?Expected forward or reverse}"

case "$ORDER" in
    forward|reverse) ;;
    *) exit 1 ;;
esac

export ACCEPTANCE_ORDER="$ORDER"
export ACCEPTANCE_LOG_DIR="$WORK/logs_round3"

PG_BIN="/usr/lib/postgresql/17/bin"
PGDATA="$WORK/pgdata_full_round3_${ORDER}"
PGSOCKET="$WORK/pgsocket"
PYTHON="/opt/issue373-acceptance/20261229T154226Z/work/venv312/bin/python"

PORT=5432
DB="trad_bot_issue373_acceptance"

cd "$ROOT"

exec > >(tee -a "$WORK/logs_round3/full_regression_${ORDER}.log") 2>&1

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
    -l "$WORK/logs_round3/postgresql_full_${ORDER}.log" \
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
    assert row[3] == 5432
    assert row[4] == (
        "/opt/issue373-acceptance/phase08_6/work/pgdata_full_round3_"
        + os.environ["ACCEPTANCE_ORDER"]
    )

    print("SCRATCH_DATABASE_IDENTITY_PASS")

finally:
    conn.close()
PY



echo "========== PRODUCTION-LIKE SCRATCH ROLE BOOTSTRAP =========="

"$PG_BIN/psql" \
    -X \
    -v ON_ERROR_STOP=1 \
    -h "$PGSOCKET" \
    -p "$PORT" \
    -U postgres \
    -d "$DB" <<'SQL'

DO $$
BEGIN

    IF current_database() <> 'trad_bot_issue373_acceptance'
       OR current_setting('port') <> '5432'
       OR NOT starts_with(
           current_setting('data_directory'),
           '/opt/issue373-acceptance/phase08_6/work/pgdata_full_round3_'
       )
    THEN
        RAISE EXCEPTION 'SCRATCH_DATABASE_IDENTITY_MISMATCH';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM pg_roles
        WHERE rolname = 'grafana_reader'
    )
    THEN
        RAISE EXCEPTION 'UNEXPECTED_PREEXISTING_GRAFANA_ROLE';
    END IF;

    CREATE ROLE grafana_reader
        LOGIN
        NOSUPERUSER
        NOCREATEDB
        NOCREATEROLE
        NOREPLICATION
        NOBYPASSRLS;

END
$$;

SELECT
    rolname,
    rolcanlogin,
    rolsuper,
    rolcreatedb,
    rolcreaterole,
    rolreplication,
    rolbypassrls
FROM pg_roles
WHERE rolname = 'grafana_reader';

SQL

echo "PRODUCTION_LIKE_SCRATCH_GRAFANA_ROLE_READY"

echo "========== FULL LINUX REGRESSION =========="

mapfile -t TESTS < <(tr -d '\r' < ACCEPTANCE_TESTS.txt)

test "${#TESTS[@]}" -eq 29

for TEST in "${TESTS[@]}"; do
    test -f "$TEST"
done

echo "TEST_MODULES=${#TESTS[@]}"
echo "ORDER=$ORDER"

test ! -e "$WORK/logs_round3/full_regression_${ORDER}.xml"
test ! -e "$WORK/logs_round3/collected_${ORDER}.txt"
test ! -e "$WORK/logs_round3/executed_${ORDER}.txt"

"$PYTHON" -m pytest \
    -q -ra \
    -p no:cacheprovider \
    -p linux_acceptance_order_plugin \
    --junitxml="$WORK/logs_round3/full_regression_${ORDER}.xml" \
    "${TESTS[@]}"

echo "========== FULL REGRESSION JUNIT GATE =========="

"$PYTHON" - <<'PY_GATE'
import os
import xml.etree.ElementTree as ET
from pathlib import Path

order = os.environ["ACCEPTANCE_ORDER"]
logs = Path(os.environ["ACCEPTANCE_LOG_DIR"])

root = ET.parse(
    logs / f"full_regression_{order}.xml"
).getroot()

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
    "tests": 691,
    "failures": 0,
    "errors": 0,
    "skipped": 0
}

collected = (
    logs / f"collected_{order}.txt"
).read_text().splitlines()

executed = (
    logs / f"executed_{order}.txt"
).read_text().splitlines()

assert len(collected) == 691
assert len(executed) == 691
assert len(set(executed)) == 691
assert collected == executed

if order == "reverse":
    forward = (
        logs / "executed_forward.txt"
    ).read_text().splitlines()

    assert executed == list(reversed(forward))

    print("ORDER_INDEPENDENCE_691_OF_691_PASS")

print(f"FULL_LINUX_REGRESSION_{order.upper()}_691_OF_691_PASS")
PY_GATE

cp \
    "$ROOT/reports/me_inverse_short_non_crypto_prospective_oos_v1/phase08_3_targeted_permission_remediation/evidence/rem04_acl_snapshot_after_remediation.json" \
    "$WORK/logs_round3/acl_snapshot_${ORDER}.json"
