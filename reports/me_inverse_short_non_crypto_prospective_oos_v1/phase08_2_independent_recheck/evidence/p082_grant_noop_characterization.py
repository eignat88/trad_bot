"""Phase 08.2 — characterization of the silent GRANT no-op (one more control).

Under ``SET ROLE trad_bot_isnco_oos``:
  * ``GRANT SELECT ... TO <nonexistent role>`` — if this errors with
    ``42704`` (undefined object) the statement IS parsed/planned/executed
    normally and only the ACL decision is a silent no-op;
  * ``GRANT SELECT ON <nonexistent table> ...`` — must error ``42P01``.

Everything is rolled back.  Writes evidence/p082_grant_noop_characterization.json.
"""
from __future__ import annotations

import json
import pathlib

import pg8000.dbapi

HERE = pathlib.Path(__file__).resolve().parent
DSN = dict(user="postgres", host="localhost", port=5432,
           database="trad_bot_issue373_p07_isolated")
S = "research_me_inverse_short_non_crypto_prospective_oos"
ROLE = "trad_bot_isnco_oos"

CASES = {
    "grant_to_undefined_role": f"GRANT SELECT ON {S}.consumer_event_log TO p082_no_such_role",
    "grant_on_undefined_table": f"GRANT SELECT ON {S}.p082_no_such_table TO PUBLIC",
    "grant_syntax_error": f"GRANT SELECT ON {S}.consumer_event_log TO",
    "grant_update_to_self_again": f"GRANT UPDATE ON {S}.consumer_event_log TO {ROLE}",
}

out = {}
c = pg8000.dbapi.connect(**DSN)
for name, sql in CASES.items():
    cur = c.cursor()
    rec = {"sql": sql}
    try:
        cur.execute(f"SET ROLE {ROLE}")
        cur.execute("SELECT current_user")
        rec["current_user"] = cur.fetchall()[0][0]
        try:
            cur.execute(sql)
            rec["result"] = "NO_ERROR"
        except Exception as exc:  # noqa: BLE001
            rec["result"] = "ERROR"
            rec["error"] = repr(exc)[:300]
    finally:
        c.rollback()
    out[name] = rec
c.close()

(HERE / "p082_grant_noop_characterization.json").write_text(
    json.dumps(out, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
print(json.dumps(out, indent=2, ensure_ascii=False, default=str))
