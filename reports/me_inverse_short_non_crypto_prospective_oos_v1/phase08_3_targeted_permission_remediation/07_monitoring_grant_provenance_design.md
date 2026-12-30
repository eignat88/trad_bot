# 07 — Monitoring grant provenance design (F-08-3-001 REM-05)

## 1. Objective

Distinguish, durably and verifiably, **pre-existing** shared monitoring
privileges from privileges **added by migration 107**, so that any rollback
can act on exactly the second class and never on the first.

## 2. Schema

Table `research_me_inverse_short_non_crypto_prospective_oos
.monitoring_grant_provenance` (created by migration 107 itself; requires
migration 104 first — explicit `ME_ISNCO_MIGRATION_ORDER` exception):

| Column | Type | Meaning |
|---|---|---|
| `id` | BIGSERIAL PK | order |
| `recorded_at` | TIMESTAMPTZ NOT NULL DEFAULT NOW() | when first recorded |
| `object_kind` | TEXT CHECK ('SCHEMA','TABLE') | object class |
| `object_name` | TEXT | e.g. `monitoring` / `monitoring.api_metric_sec` |
| `grantee` | TEXT | e.g. `grafana_reader` |
| `privilege` | TEXT CHECK ('USAGE','SELECT') | the exact privilege |
| `preexisting` | BOOLEAN NOT NULL | true = shared infrastructure (preserve) |
| `acl_before` | TEXT | raw `pg_namespace.nspacl` / `pg_class.relacl` at recording time (audit) |

`UNIQUE (object_kind, object_name, grantee, privilege)` — **append-once**:
re-applying 107 never overwrites the initial state («не затирает initial
state при повторном применении»).

The table's own grant surface is declared with it (F-07-GRANT closure):
`SELECT` for `grafana_reader` (read-only audit surface, like every other local
table), **nothing** for the runtime role — only the migration writes provenance
rows.

## 3. Detection semantics

`preexisting` is computed with `has_schema_privilege()` /
`has_table_privilege()` on the **effective** privilege — deliberately,
because production rights may arrive via role membership
(e.g. `grafana_reader` inheriting a group).  A membership that produces
effective rights therefore counts as pre-existing → preserved.  On this
cluster `grafana_reader` has `rolinherit = false`, so only memberships
`WITH INHERIT TRUE` are effective — the harness documents and tests both
cases (report 02 §3).

Raw ACL text (`acl_before`) is stored as audit evidence of the pre-state.

## 4. Rollback semantics (see report 08)

| Provenance state | Rollback action |
|---|---|
| row `preexisting = true` | PRESERVE + NOTICE (shared infrastructure) |
| row `preexisting = false` | REVOKE exactly that privilege; `DELETE` the row (acted once) |
| no table / no rows (uncertain) | PRESERVE everything + NOTICE demanding an administrative decision |

Forbidden: automatic REVOKE merely because the migration ran; touching
`tradbot_analyst` / `tradbot_monitor`; expanding SELECT to the whole
`monitoring` schema; structure/owner changes; upstream grants.

## 5. Verified behavior (live, isolated cluster)

Scenario matrix 01–11 in report 03 §3 (all PASS): pre-existing both /
USAGE-only / SELECT-only, membership-effective, clean install, idempotent
re-apply, missing table (prerequisite OPEN), idempotent rollback, foreign
monitoring grants untouched, dashboards keep data, failed migration leaves
no ACL change and no provenance rows (provenance + grants are transactional).
