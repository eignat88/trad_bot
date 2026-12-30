# Resource Limits Proposal (Issue #373 Phase 06.9)

**Status: PROPOSAL ONLY.** Final values require a baseline resource
measurement (isolated Linux rehearsal) and owner approval — this closes the
F-11-2 / F-11-1 resource-criteria gap at deployment time, not before.

## 1. Runtime process (`trad-bot-me-inverse-short-non-crypto-oos-v1.service`)

| Resource | Proposal | Rationale |
|---|---|---|
| MemoryMax | 768M | shared candle cache + bounded queues must fit; RSS telemetry (runtime_health) feeds the real value |
| MemoryHigh | 512M | soft throttle before OOM |
| CPUQuota | 50% | one core-half; runtime is I/O-bound (DB/candles) |
| TasksMax | 64 | connection + worker threads bounded |
| IOWeight | 50 | research workload must not starve production scanner |

## 2. PostgreSQL (research connections)

| Control | Proposal |
|---|---|
| statement_timeout | 10 000 ms per query (per-cycle budget) |
| idle_in_transaction_session_timeout | 30 000 ms (**Issue #360 hardening** — no idle-in-transaction) |
| Max connections (role-scoped) | 4 |

## 3. Grafana dashboard load (RC-06-1)

| Control | Proposal |
|---|---|
| Overview refresh | 1m (confirmed by measurement before activation) |
| Detailed/diagnostic sections | 5m+ or collapsed |
| Queries per refresh | bounded by shared-aggregation templates (measured in `grafana/perf_model.py` harness) |
| Query latency budget | ≤ 500 ms/panel (EXPLAIN validation) |

## 4. Measurement gate

Numbers above are provisional until: (a) baseline RSS/CPU measured on the
isolated Linux rehearsal; (b) `grafana/perf_model.py` measurements recorded;
(c) owner approval. Gate name: `PRODUCTION_RESOURCE_LIMITS_APPROVED`.
