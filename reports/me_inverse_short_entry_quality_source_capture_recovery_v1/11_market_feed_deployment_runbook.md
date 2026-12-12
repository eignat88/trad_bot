# Issue #359 — Market Feed Integration: Manual VPS Deployment Runbook (п.11)

**Status before execution:** `MARKET_FEED_INTEGRATION_READY_FOR_DEPLOYMENT`
**VPS is NOT modified yet** — every command below is prepared for a HUMAN
run after separate owner approval.  After approval, the ONLY service that may
be restarted is `trad-bot-me-entry-quality-prospective-oos.service`.
Scanner, monitor, OOS2 V2 and V3 are NEVER restarted.

Node: `root@91.99.60.150` (`trad-bot-01`), repo `/opt/trad_bot`,
release venv `/opt/trad_bot_me_entry_quality_prospective_oos_release/.venv`,
DB `trad_bot` (peer auth via `sudo -u postgres psql`).

---

## 1. Change set (Git commit)

**Commit `fbfbf4e`** — `feat(#359): production market feed integration (MDV1)`.

| file | change |
| --- | --- |
| `app/research/me_entry_quality_prospective_oos_v1/market_feed_mdv1.py` | NEW — PQO Production Market Adapter (MDV1/Bybit) |
| `app/research/me_entry_quality_prospective_oos_v1/runtime_service.py` | PIT ordering (fetch → decision cutoff), shared fetch, multi-candle exit walk, feed-health / exit-eval observation rows, `market_feed_health()` |
| `app/research/me_entry_quality_prospective_oos_v1/cli.py` | `--market-provider {memory,jsonl,mdv1}`, fail-closed `MARKET_FEED_NOT_CONFIGURED`, read-only `market-feed-preflight` |
| `app/research/me_entry_quality_prospective_oos_v1/constants.py` | `IMPLEMENTATION_REVISION = "me-pqo-v1-market-feed-integration-v1"` (outside the protocol fingerprint) |
| `app/market_data/mdv1/rows.py` | NEW — turnover-preserving raw kline normalization (isolated cache identity `MDV1_KLINE1M_TURNOVER_V1`) |
| `app/exchange/bybit_client.py` | additive `get_klines_raw()` (global-limiter-routed; existing consumers unchanged) |
| `app/paper/me_long_v2_inverse_short_oos2_v2/market_data.py` | read-only `funding_history()` accessor (+ the previously uncommitted Issue #341 period-aware funding work it depends on) |
| `tests/test_me_pqo_market_feed_integration_v1.py` | NEW — 24 integration tests (п.10 groups) |
| `tests/test_me_inverse_short_entry_quality_oos_v1_grafana_contract.py` | +5 market-feed contract tests (33 total) |
| `tools/research/build_me_pqo_grafana_dashboard.py` | Market Feed Health row (13 metrics) + Market Feed Fix & Trading Accumulation |
| `tools/research/me_pqo_market_feed_smoke_v1.py` | NEW — real market-data smoke test (read-only) |
| `monitoring/grafana/dashboards/me-inverse-short-entry-quality-oos-v1.json` | 84 panels / 12 rows |
| `sql/monitoring/me_inverse_short_entry_quality_oos_v1_panels.sql` | regenerated panel catalogue |

Also part of the same package (deployed earlier / same commit): the
`app/research/me_entry_quality_prospective_oos_v1/` research package, SQL
migrations 098/099/100 and the source-capture recovery tests.

## 2. Dependencies / Python venv

**Nothing new to install.**  The adapter uses `requests` (already pulled in
by `app.exchange.bybit_client`) and the stdlib.  Do NOT install anything
into other services' venvs.  Preflight verifies imports:

```bash
/opt/trad_bot_me_entry_quality_prospective_oos_release/.venv/bin/python -c \
  "import app.exchange.bybit_client, app.market_data.mdv1.rows, app.research.me_entry_quality_prospective_oos_v1.market_feed_mdv1"
```

## 3. Provider configuration

* Provider flag: `--market-provider mdv1` (production).  `memory`/`jsonl`
  remain for testing; in `--source db` mode the empty `InMemoryMarketFeed` is
  **forbidden** — the process aborts with `MARKET_FEED_NOT_CONFIGURED`.
* Credentials: Bybit PUBLIC market endpoints only (tickers/klines/funding
  history) — no API key is used or required for this feed.
* Cache: **no new cache directory**.  The turnover path uses an in-memory
  tape under the isolated identity `MDV1_KLINE1M_TURNOVER_V1`; existing MDV1
  store files and consumers are untouched.
* Rate limiting: all requests go through the existing `BybitClient` +
  `GLOBAL_BYBIT_RATE_LIMITER_V1` shared limiter (no bypass).

## 4. systemd drop-in (the ONLY service changed)

```bash
mkdir -p /etc/systemd/system/trad-bot-me-entry-quality-prospective-oos.service.d
cat > /etc/systemd/system/trad-bot-me-entry-quality-prospective-oos.service.d/market-feed.conf <<'DROPIN'
[Service]
# Issue #359: production market feed (MDV1).  Fail-closed: without this flag
# the DB-mode service refuses to start (MARKET_FEED_NOT_CONFIGURED).
ExecStart=
ExecStart=/opt/trad_bot_me_entry_quality_prospective_oos_release/.venv/bin/python \
  -m app.research.me_entry_quality_prospective_oos_v1.cli \
  --source db run --interval 60 --market-provider mdv1
DROPIN
```

(Verify the exact current `ExecStart` first with
`systemctl cat trad-bot-me-entry-quality-prospective-oos.service` and merge
any pre-existing flags — e.g. `--dsn`/env — unchanged.)

## 5. Pre-deploy backup (mandatory)

```bash
TS=$(date -u +%Y%m%dT%H%M%SZ)
mkdir -p /root/trad_bot_backups/issue359_market_feed_$TS
# code snapshot
cp -a /opt/trad_bot/app/research/me_entry_quality_prospective_oos_v1 \
      /root/trad_bot_backups/issue359_market_feed_$TS/
# current service file + any drop-ins
systemctl cat trad-bot-me-entry-quality-prospective-oos.service \
  > /root/trad_bot_backups/issue359_market_feed_$TS/service.txt 2>&1
cp -a /etc/systemd/system/trad-bot-me-entry-quality-prospective-oos.service.d \
      /root/trad_bot_backups/issue359_market_feed_$TS/ 2>/dev/null || true
# durable research state (activation/source/cursors/balances)
sudo -u postgres pg_dump -d trad_bot -t 'research_me_entry_quality_prospective_oos.*' \
  > /root/trad_bot_backups/issue359_market_feed_$TS/research_schema.sql
# Grafana dashboard (will be redeployed with new panels)
cp /var/lib/grafana/dashboards/trad_bot/me-inverse-short-entry-quality-oos-v1.json \
   /root/trad_bot_backups/issue359_market_feed_$TS/dashboard.before.json
```

## 6. Deployment commands

```bash
# 1. ship the code (from the workstation; adjust rsync/scp to your flow)
rsync -av --delete \
  app/research/me_entry_quality_prospective_oos_v1/ \
  root@91.99.60.150:/opt/trad_bot/app/research/me_entry_quality_prospective_oos_v1/
rsync -av app/market_data/mdv1/rows.py root@91.99.60.150:/opt/trad_bot/app/market_data/mdv1/rows.py
rsync -av app/exchange/bybit_client.py root@91.99.60.150:/opt/trad_bot/app/exchange/bybit_client.py
rsync -av app/paper/me_long_v2_inverse_short_oos2_v2/market_data.py \
  root@91.99.60.150:/opt/trad_bot/app/paper/me_long_v2_inverse_short_oos2_v2/market_data.py

# 2. hash verification (all files identical to the workstation)
md5sum /opt/trad_bot/app/research/me_entry_quality_prospective_oos_v1/{market_feed_mdv1,runtime_service,cli,constants}.py

# 3. read-only market-feed preflight BEFORE touching the service
/opt/trad_bot_me_entry_quality_prospective_oos_release/.venv/bin/python \
  -m app.research.me_entry_quality_prospective_oos_v1.cli \
  market-feed-preflight --market-provider mdv1 --symbols BTCUSDT,METAUSDT,ATUSDT
# expect: "result": "PASS", "admission": "NOT_STARTED", "positions_written": 0

# 4. migrations check (098/099/100 already applied in earlier phases)
/opt/trad_bot_me_entry_quality_prospective_oos_release/.venv/bin/python \
  -m app.research.me_entry_quality_prospective_oos_v1.cli migrate-check

# 5. install the drop-in and restart ONLY the research runtime
systemctl daemon-reload
systemctl restart trad-bot-me-entry-quality-prospective-oos.service
systemctl is-active trad-bot-me-entry-quality-prospective-oos.service   # active
# scanner / monitor / oos2-v2 / v3 services: NEVER touched

# 6. deploy the Grafana dashboard + panels catalogue
install -m 0644 -o grafana -g grafana \
  monitoring/grafana/dashboards/me-inverse-short-entry-quality-oos-v1.json \
  /var/lib/grafana/dashboards/trad_bot/me-inverse-short-entry-quality-oos-v1.json
install -m 0644 sql/monitoring/me_inverse_short_entry_quality_oos_v1_panels.sql \
  /opt/trad_bot/sql/monitoring/
```

## 7. Read-only validation SQL (post-deploy)

```bash
q() { sudo -u postgres psql -d trad_bot -X -A -t -F' | ' -c "$1"; }

# invariants: freeze_ts / activation / balances unchanged
q "SELECT status, freeze_ts, substr(protocol_fingerprint,1,8) FROM research_me_entry_quality_prospective_oos.activation"
q "SELECT variant_id, balance FROM research_me_entry_quality_prospective_oos.virtual_balance ORDER BY 1"
# no pre-freeze rows, no expired-signal entries
q "SELECT count(*) FROM research_me_entry_quality_prospective_oos.source_event WHERE signal_time <= (SELECT freeze_ts FROM research_me_entry_quality_prospective_oos.activation)"
# MARKET_FEED_FIX_TS appears after the first cycle with the new revision
q "SELECT implementation_revision, started_at FROM research_me_entry_quality_prospective_oos.runtime_run ORDER BY started_at DESC LIMIT 3"
# feed-health rows flow (PIT provenance with real receipt times)
q "SELECT symbol, price_source, observed_market_price, received_at, source_coverage->'coverage'->>'complete_windows' FROM research_me_entry_quality_prospective_oos.execution_observation WHERE source_coverage->>'kind'='MARKET_FEED_HEALTH' ORDER BY captured_at DESC LIMIT 8"
# VWAP120 window actually complete on the traded symbols
q "SELECT DISTINCT ON (symbol) symbol, (source_coverage->'coverage'->>'rows') AS rows, (source_coverage->'coverage'->>'turnover_rows') AS turnover_rows FROM research_me_entry_quality_prospective_oos.execution_observation WHERE source_coverage->>'kind'='MARKET_FEED_HEALTH' ORDER BY symbol, captured_at DESC"
```

Also run the dashboard validator from the workstation (read-only):

```bash
.venv/Scripts/python tools/research/validate_me_pqo_grafana_dashboard.py \
  --json monitoring/grafana/dashboards/me-inverse-short-entry-quality-oos-v1.json \
  --dsn "$DSN" --execute --snapshot   # -> RESULT: VALIDATION PASS
```

## 8. Rollback commands

```bash
# 1. stop the market feed path: revert to the previous ExecStart
rm -f /etc/systemd/system/trad-bot-me-entry-quality-prospective-oos.service.d/market-feed.conf
systemctl daemon-reload
# 2. restore the previous code tree
cp -a /root/trad_bot_backups/issue359_market_feed_$TS/me_entry_quality_prospective_oos_v1/. \
      /opt/trad_bot/app/research/me_entry_quality_prospective_oos_v1/
# 3. restore the previous dashboard
install -m 0644 -o grafana -g grafana \
  /root/trad_bot_backups/issue359_market_feed_$TS/dashboard.before.json \
  /var/lib/grafana/dashboards/trad_bot/me-inverse-short-entry-quality-oos-v1.json
# 4. restart ONLY the research runtime
systemctl restart trad-bot-me-entry-quality-prospective-oos.service
# durable data (freeze_ts / activation / source_event / cursors / balances)
# needs NO restore: this deployment writes no protocol rows and the
# append-only ledgers are untouched by the rollback.
```

## 9. Invariants that must hold after deployment

* `activation`: `ACTIVE | 2026-12-11 09:49:58.741648+00 | 9c918fd8…` unchanged;
* virtual balances `10000.0` × 4 (unless real paper positions have since been
  opened and closed — that is EXPECTED after the feed is live);
* zero rows with `signal_time <= freeze_ts` in `source_event` /
  `admission_decision` / `position_ledger`;
* **no entry is ever opened for an EXPIRED signal** (frozen TTL guard, retried
  pre-admission check preserved);
* protocol fingerprint `9c918fd8…` — `cli verify-fingerprint` returns PASS.

## 10. Status transitions

| when | status |
| --- | --- |
| now (this runbook prepared, VPS untouched) | `MARKET_FEED_INTEGRATION_READY_FOR_DEPLOYMENT` |
| after deployment, before any new source signal is admitted | `MARKET_FEED_DEPLOYED_AWAITING_SOURCE` |
| after a REAL paper entry is confirmed and correctly managed end-to-end | `MARKET_FEED_OPERATIONAL` |
| `ACTIVE_ACCUMULATION_VALIDATED` | only after the full previously agreed criteria checklist **and** the owner decision on funding findings F1/F2 (`10_funding_semantics_reconciliation.md`) |
