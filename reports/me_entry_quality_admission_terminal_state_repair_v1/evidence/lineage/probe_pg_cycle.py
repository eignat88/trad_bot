"""Probe: why a PG-backed service cycle records no decision/position."""
import os
import sys

sys.path.insert(0, os.getcwd())
os.environ["ME_PQO_TEST_PORT"] = os.environ.get("ME_PQO_TEST_PORT", "5432")

from app.research.me_entry_quality_prospective_oos_v1.constants import (  # noqa: E402
    EXPERIMENT_ID, PROTOCOL_VERSION, SCHEMA,
)
from app.research.me_entry_quality_prospective_oos_v1.persistence import (  # noqa: E402
    Repository,
)
from app.research.me_entry_quality_prospective_oos_v1.testing import BASE, at  # noqa: E402
from tests.me_pqo_v1_fixtures import scratch_database  # noqa: E402
from tests.test_me_entry_quality_prospective_oos_v1_runtime_service import (  # noqa: E402
    feed_event, make_service,
)

FP = "9c918fd85c0587c8985865ddb3c92107975a2b559304b4c9a5c7dca235725357"

with scratch_database() as dsn:
    repo = Repository(dsn).connect()
    with repo.transaction():
        repo.connect()
        with repo._conn.cursor() as cur:
            cur.execute(
                f"INSERT INTO {SCHEMA}.activation "
                "(experiment_id, status, freeze_ts, protocol_version, "
                " protocol_fingerprint) VALUES (%s, %s, %s, %s, %s) "
                "ON CONFLICT (experiment_id) DO NOTHING",
                (EXPERIMENT_ID, "ACTIVE", BASE, PROTOCOL_VERSION, FP))

    service, _r, transport = make_service(repo=repo, funding_rate=0.0)
    feed_event(transport, "e1")
    report = service.cycle(at(1.0))
    import json
    print("CYCLE REPORT:")
    print(json.dumps(report, indent=2, default=str))
    rt = service.runtimes["A"]
    print("positions:", len(rt.state.positions))
    print("pending:", list(rt.state.pending))
    print("terminal:", rt.state.terminal)
    print("decisions:", [(d.attempt_no, d.status) for d in rt.state.decisions])
    with repo.readonly() as ro:
        print("admission rows:", ro.query(
            "SELECT count(*) AS n FROM "
            "research_me_entry_quality_prospective_oos.admission_decision"))
        print("source rows:", ro.query(
            "SELECT count(*) AS n FROM "
            "research_me_entry_quality_prospective_oos.source_event"))
    repo.close()
