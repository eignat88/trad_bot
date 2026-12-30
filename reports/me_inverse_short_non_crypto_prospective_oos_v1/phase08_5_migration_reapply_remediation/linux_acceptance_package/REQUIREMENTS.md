# Linux Acceptance Package — REQUIREMENTS (Issue #373, Phase 08.5)

1. **Isolation**: dedicated non-production host/container, non-root user,
   network namespace without egress (`ip route show default` empty), scratch
   `initdb` PostgreSQL 17 cluster on localhost/unix-socket only — never
   production, never VPS.
2. **Environment**: Python 3.12 venv with `pg8000`; `TEST_PG_DSN` /
   `TEST_DB_*` wired to the scratch cluster; research DuckDB opened
   `READ ONLY`.
3. **Prohibited**: production PostgreSQL access, Grafana publication, Bybit
   API, service restarts, activation change, merge/push without separate
   permission. `ACTIVATION=DISABLED`, `MESNCO_OOS_ENABLED=0`,
   `protocol_fingerprint=null`.
4. **Run order** (`run_permission_acceptance_v5.sh`):
   isolation gate → candidate manifest check → targeted battery (95) →
   migration re-apply probe (both applies `f|f|f`) → full regression
   (forward + reversed, 691) → replay parity (42, bit-exact A/B/C/D) →
   package `SHA256SUMS.csv` check.
5. **Evidence to archive**: logs, junit XML, `migration_reapply_acl.txt`,
   manifest check output — no credentials anywhere.
