# 06 — Production ACL preflight evidence (VPS READ ONLY, 2026-12-29)

**Source:** Phase 08.3 owner task brief / VPS READ ONLY Preflight 2026-12-29.
**Status:** recorded facts — **NOT re-verified against the VPS in this phase**
(production PostgreSQL access is forbidden for Phase 08.3; these values drive
the rollback-safety contract of report 03).

## 1. Server facts

| Item | Value |
|---|---|
| Host | production VPS (Issue #373 deployment target) |
| Kernel | Linux 5.15.0-208 |
| Python | 3.10.12 |
| PostgreSQL | 17.12 (production) |
| systemd | 249 |
| cgroups | v2 |
| RAM | 3815 MiB (~2342 free at preflight) |
| Swap | 0 |
| Free disk | 22 GB |
| Database | `trad_bot` |

## 2. Monitoring ACL facts (drive F-08-3-001)

* `grafana_reader` **already had**, before NON_CRYPTO OOS ever ran:
  * `USAGE ON SCHEMA monitoring`
  * `SELECT ON monitoring.api_metric_sec`
* ACL of schema `monitoring`:

  ```
  {postgres=arwdDxtm/postgres,
   tradbot_monitor=arw/postgres,
   grafana_reader=r/postgres,
   tradbot_analyst=r/postgres}
  ```

* `monitoring.api_metric_sec` columns: `event_second timestamptz`,
  `unit_name text`, `endpoint text`, `event_kind text`, `result text`,
  `ret_code text`, `status_code text`, `event_count bigint`.
* Non_CRYPTO schema/roles were **absent** on the VPS at preflight → migration
  107 does not (and must not) widen production rights.

## 3. Consequences enforced by the remediated SQL

1. Monitoring permissions are **shared infrastructure** — the operational
   rollback of NON_CRYPTO OOS preserves them (migration 107 records
   pre-existing state first; rollback revokes only 107-added grants).
2. Never revoke `tradbot_analyst` / `tradbot_monitor`; never expand SELECT to
   the whole `monitoring` schema; never touch structure/owners; no upstream
   grants; no dashboard changes.
3. The provenance mechanism distinguishes pre-existing vs newly added grants
   per (object, grantee, privilege) and is append-once.
4. On uncertain provenance → preserve + WARNING + administrative decision.
   Never auto-REVOKE just because the migration ran.

## 4. Linux acceptance target facts (see report 15)

* acceptance root: `/opt/issue373-acceptance`
* separate PostgreSQL scratch cluster, **unix socket only, no TCP**;
* no production PostgreSQL, no Bybit API;
* RAM/CPU/process limits; no overlap with the Issue #363 environment.
