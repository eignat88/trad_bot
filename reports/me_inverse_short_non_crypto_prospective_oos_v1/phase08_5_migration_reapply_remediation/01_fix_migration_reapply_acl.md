# 01 — Fix: migration-reapply ACL firewall (F-08-4-001)

**Gate:** `MIGRATION_REAPPLY_ACL_PASS` — **PASS** (GREEN run
`evidence/rem085_green_pytest.txt`: 20/20)

## 1. Principle

The provenance ledger `research_me_inverse_short_non_crypto_prospective_oos
.monitoring_grant_provenance` is an **administrative** table (grant-provenance
audit written only by migration 107).  The consumer runtime role
`trad_bot_isnco_oos` must hold **nothing** on it — no SELECT/INSERT/UPDATE/
DELETE/TRUNCATE, and no `USAGE` on its `id` sequence — regardless of how many
times and in which order the migrations are applied.

Migration 105's blanket grants (`ON ALL TABLES` / `ON ALL SEQUENCES`) are
sanctioned for the 22+1 data tables of 104/106 — but must never capture the
admin ledger.  Instead of restructuring 105's blanket design (large blast
radius, textual-test coupling), Phase 08.5 adds an **idempotent re-apply
firewall** to BOTH migrations:

### 1.1 Migration 105 (after the blanket grants, inside the transaction)

```sql
DO $$
DECLARE
    v_seq TEXT;
BEGIN
    IF to_regclass('...monitoring_grant_provenance') IS NOT NULL THEN
        EXECUTE 'REVOKE ALL ON TABLE ...monitoring_grant_provenance FROM trad_bot_isnco_oos';
        v_seq := pg_get_serial_sequence('...monitoring_grant_provenance', 'id');
        IF v_seq IS NOT NULL THEN
            EXECUTE format('REVOKE ALL ON SEQUENCE %s FROM trad_bot_isnco_oos', v_seq);
        END IF;
    END IF;
END
$$;
```

Effect: a **re-apply of 105 alone** (after 107) converges back to the
least-privilege surface.

### 1.2 Migration 107 (after its grants, defense in depth)

The same guard re-asserted at the end of 107: a **re-apply of 107 alone**
also repairs the surface, so every order (105 alone / 107 alone / the full
104–107 chain / repeated chains) is idempotent and safe.

### 1.3 What is NOT changed

* the blanket grants of 105 for the data tables (22 of 104 + consumer ledger
  of 106) — untouched;
* the sanctioned surface of the provenance ledger — `grafana_reader` keeps its
  explicit read-only `SELECT` (audit visibility, F-07-GRANT closure in 107);
* migration 106 and its column grant (F-08-2-001) — untouched;
* no trading / admission / funding / replay code — untouched (proof in 04).

## 2. Verification matrix (live, isolated cluster)

| Scenario | Gate | Result |
|---|---|---|
| first apply 104→107 → probe `f|f|f` | `MIGRATION_REAPPLY_ACL_PASS` | PASS |
| re-apply FULL chain → probe `f|f|f` (RED was `t|t|t`) | `MIGRATION_REAPPLY_ACL_PASS` | PASS |
| re-apply 105 alone → `f|f|f` | `MIGRATION_REAPPLY_ACL_PASS` | PASS |
| re-apply 107 alone → `f|f|f` | `MIGRATION_REAPPLY_ACL_PASS` | PASS |
| 3× chain re-apply idempotent → `f|f|f` | `MIGRATION_REAPPLY_ACL_PASS` | PASS |
| ACL before/after comparison across re-apply = zero runtime delta | `MIGRATION_REAPPLY_ACL_PASS` | PASS |

## 3. Provenance ledger least privilege

`PROVENANCE_LEDGER_LEAST_PRIVILEGE_PASS` — **PASS**:

| Probe (`SET ROLE trad_bot_isnco_oos`) | Expected | Result |
|---|---|---|
| SELECT on provenance | 42501 | denied |
| INSERT | 42501 | denied |
| UPDATE | 42501 | denied |
| DELETE | 42501 | denied |
| TRUNCATE (privilege check) | absent | absent |
| `USAGE` on `monitoring_grant_provenance_id_seq` | absent | absent |
| live `SET ROLE grafana_reader` INSERT | 42501 | denied |
| `grafana_reader` SELECT (sanctioned audit read) | granted | granted |

Full matrix + ACL snapshots in `evidence/` (report 03).
