"""Probe: why activation_state() is not ACTIVE on a scratch PG database."""
import os
import sys

sys.path.insert(0, os.getcwd())
os.environ["ME_PQO_TEST_PORT"] = os.environ.get("ME_PQO_TEST_PORT", "5432")

from app.research.me_entry_quality_prospective_oos_v1.constants import (  # noqa: E402
    EXPERIMENT_ID, PROTOCOL_VERSION, SCHEMA,
)
from app.research.me_entry_quality_prospective_oos_v1.persistence import (  # noqa: E402
    Repository, SQL_STATEMENTS,
)
from app.research.me_entry_quality_prospective_oos_v1.testing import BASE  # noqa: E402
from tests.me_pqo_v1_fixtures import scratch_database  # noqa: E402

FP = "9c918fd85c0587c8985865ddb3c92107975a2b559304b4c9a5c7dca235725357"

with scratch_database() as dsn:
    repo = Repository(dsn).connect()
    print("EXPERIMENT_ID =", repr(EXPERIMENT_ID))
    with repo.transaction():
        repo.connect()
        with repo._conn.cursor() as cur:
            cur.execute(
                f"INSERT INTO {SCHEMA}.activation "
                "(experiment_id, status, freeze_ts, protocol_version, "
                " protocol_fingerprint) VALUES (%s, %s, %s, %s, %s) "
                "ON CONFLICT (experiment_id) DO NOTHING",
                (EXPERIMENT_ID, "ACTIVE", BASE, PROTOCOL_VERSION, FP))
    with repo.readonly() as ro:
        row = ro.activation_row()
    print("activation_row ->", row)
    with repo.readonly() as ro:
        raw = ro.query(SQL_STATEMENTS["select_activation"], (EXPERIMENT_ID,))
    print("select_activation ->", raw)
    repo.close()
