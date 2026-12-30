"""Phase 08.5 — local reproduction of the Linux acceptance re-apply probe.

Mirrors ``run_permission_acceptance_v4.sh`` (D:\\py_pro\\trad_bot_issue373_evidence
\\phase08_4_linux): apply the candidate chain 104->107 in a fresh-database
semantics (the provenance table is dropped first so 105 sees a state where the
table does not exist yet), probe the runtime role ACL on
``monitoring_grant_provenance`` (SELECT | INSERT | id-sequence USAGE), re-apply
the chain and probe again.  Expected after the Phase 08.5 remediation:

    FIRST_APPLY_RUNTIME_ACL=f|f|f
    REAPPLY_RUNTIME_ACL=f|f|f

Usage: python rem085_reapply_probe.py
Writes: rem085_reapply_probe.txt
"""
import os
import pathlib
import sys

sys.path.insert(0, r"D:\py_pro\trad_bot_issue373\.test_deps")
sys.path.insert(0, r"D:\py_pro\trad_bot_issue373")

import pg8000  # noqa: E402

from app.research.me_inverse_short_non_crypto_prospective_oos_v1.store import (  # noqa: E402
    parse_dsn,
)

ROOT = pathlib.Path(r"D:\py_pro\trad_bot_issue373")
OUT = ROOT / (
    "reports/me_inverse_short_non_crypto_prospective_oos_v1/"
    "phase08_5_migration_reapply_remediation/evidence/rem085_reapply_probe.txt"
)

PROVENANCE = "research_me_inverse_short_non_crypto_prospective_oos.monitoring_grant_provenance"
CHAIN = [
    "104_me_inverse_short_non_crypto_prospective_oos_v1.sql",
    "105_me_inverse_short_non_crypto_prospective_oos_v1_grants.sql",
    "106_me_inverse_short_non_crypto_prospective_oos_v1_consumer_ledger.sql",
    "107_me_inverse_short_non_crypto_prospective_oos_v1_grafana_monitoring_grants.sql",
]


def split_sql(text):
    import re

    statements, buf = [], []
    i, n = 0, len(text)
    in_single = in_dollar = in_line = in_block = False
    dollar_tag = ""
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if in_line:
            buf.append(ch)
            if ch == "\n":
                in_line = False
        elif in_block:
            buf.append(ch)
            if ch == "*" and nxt == "/":
                buf.append(nxt)
                i += 1
                in_block = False
        elif in_dollar:
            buf.append(ch)
            if ch == "$" and text.startswith(dollar_tag, i):
                buf.append(dollar_tag[1:])
                i += len(dollar_tag) - 1
                in_dollar = False
        elif in_single:
            buf.append(ch)
            if ch == "'":
                if nxt == "'":
                    buf.append(nxt)
                    i += 1
                else:
                    in_single = False
        else:
            if ch == "-" and nxt == "-":
                buf.append(ch)
                in_line = True
            elif ch == "/" and nxt == "*":
                buf.append(ch)
                in_block = True
            elif ch == "'":
                buf.append(ch)
                in_single = True
            elif ch == "$":
                m = re.match(r"\$[A-Za-z_]*\$", text[i:])
                if m:
                    dollar_tag = m.group(0)
                    buf.append(dollar_tag)
                    i += len(dollar_tag) - 1
                    in_dollar = True
                else:
                    buf.append(ch)
            elif ch == ";":
                stmt = "".join(buf).strip()
                if stmt:
                    statements.append(stmt)
                buf = []
            else:
                buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        statements.append(tail)
    return statements


def main() -> None:
    conn = pg8000.connect(**parse_dsn(os.environ["TEST_PG_DSN"]))
    cur = conn.cursor()

    def run(sql, params=()):
        cur.execute(sql, params)
        out = [tuple(r) for r in cur.fetchall()] if cur.description is not None else []
        conn.commit()
        return out

    def apply_chain():
        for name in CHAIN:
            for stmt in split_sql((ROOT / "sql" / "migrations" / name).read_text(encoding="utf-8")):
                try:
                    cur.execute(stmt)
                except Exception:
                    conn.rollback()
                    raise
        conn.commit()

    def probe():
        rows = run(
            "SELECT has_table_privilege('trad_bot_isnco_oos', %s, 'SELECT'), "
            "has_table_privilege('trad_bot_isnco_oos', %s, 'INSERT'), "
            "has_sequence_privilege('trad_bot_isnco_oos', pg_get_serial_sequence(%s, 'id'), 'USAGE')",
            (PROVENANCE, PROVENANCE, PROVENANCE),
        )
        return "|".join("t" if v else "f" for v in rows[0])

    # fresh-database semantics: 105 must not see the admin table yet
    run(f"DROP TABLE IF EXISTS {PROVENANCE}")
    apply_chain()
    before = probe()
    apply_chain()
    after = probe()

    lines = [
        f"FIRST_APPLY_RUNTIME_ACL={before}",
        f"REAPPLY_RUNTIME_ACL={after}",
    ]
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    assert before == "f|f|f" and after == "f|f|f", "MIGRATION_REAPPLY_ACL_FAIL"
    print("MIGRATION_REAPPLY_ACL_PASS")
    conn.close()


if __name__ == "__main__":
    main()
