#!/usr/bin/env python3
"""Generate `monitoring/grafana/dashboards/me-inverse-short-entry-quality-oos-v1.json`.

Deterministic: running this twice produces byte-identical output.

Design rules enforced here:
  * exactly ONE datasource reference, from DATASOURCE below
  * every panel SQL is SELECT-only and schema-qualified
  * every time-series query is bounded by $__timeFilter or the freeze timestamp
  * ratios on an empty sample return NULL, never 0
  * closed-position PnL comes from position_ledger; close_leg_ledger is used
    only for partial-close detail, never summed together with it
  * no secrets, no credentials
"""
from __future__ import annotations

import json
import os

# --------------------------------------------------------------------------
# Instance-specific datasource. `trad_bot_postgres` is the datasource NAME on
# trad-bot-01; its registered UID is `eg475l8387j0gd`. Override per instance.
# --------------------------------------------------------------------------
DATASOURCE_UID = os.environ.get("PQO_GRAFANA_DS_UID", "eg475l8387j0gd")
DATASOURCE = {"type": "postgres", "uid": DATASOURCE_UID}

UID = "me-inverse-short-entry-quality-oos-v1"
TITLE = "ME Inverse SHORT — Entry Quality OOS"
FREEZE_TS = "2026-12-11T09:49:58.741648+00:00"
S = "research_me_entry_quality_prospective_oos"

# Single source of truth for variant colours (TZE-fixed).
VARIANTS = [
    ("A", "A_CONTROL",   "#808080"),
    ("C", "C_VWAP",      "#3366CC"),
    ("J", "J_VWAP_WICK", "#2CA02C"),
    ("K", "K_VWAP_TTL",  "#9467BD"),
]

CAPACITY = 12
INITIAL_BALANCE = 10000.0

# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


def _target(sql: str, ref: str = "A", fmt: str = "time_series") -> dict:
    return {"datasource": DATASOURCE, "rawSql": sql, "format": fmt,
            "refId": ref, "editorMode": "code"}


def _overrides() -> list:
    out = []
    for i, (vid, name, colour) in enumerate(VARIANTS):
        out.append({
            "matcher": {"id": "byName", "options": name},
            "properties": [{"id": "color", "value": {"fixedColor": colour, "mode": "fixed"}}],
        })
        out.append({
            "matcher": {"id": "byName", "options": vid},
            "properties": [{"id": "color", "value": {"fixedColor": colour, "mode": "fixed"}}],
        })
    return out


def ts(pid: int, title: str, sql: str, desc: str = "", unit: str = "short",
       h: int = 8, w: int = 12, x: int = 0, y: int = 0, lines: bool = True) -> dict:
    return {
        "id": pid, "type": "timeseries" if lines else "barchart",
        "title": title, "description": desc,
        "datasource": DATASOURCE,
        "gridPos": {"h": h, "w": w, "x": x, "y": y},
        "fieldConfig": {"defaults": {"unit": unit, "decimals": 4,
                                     "custom": {"drawStyle": "line" if lines else "bars",
                                                "lineWidth": 1, "fillOpacity": 8}},
                        "overrides": _overrides()},
        "options": {"legend": {"displayMode": "table", "placement": "bottom",
                               "calcs": ["lastNotNull", "mean", "max"]}},
        "targets": [_target(sql)],
    }


def stat(pid: int, title: str, sql: str, desc: str = "", unit: str = "short",
         h: int = 4, w: int = 6, x: int = 0, y: int = 0,
         decimals: int | None = 4) -> dict:
    field_defaults = {"unit": unit, "noValue": "N/A"}
    if decimals is not None:
        field_defaults["decimals"] = decimals
    return {
        "id": pid, "type": "stat", "title": title, "description": desc,
        "datasource": DATASOURCE,
        "gridPos": {"h": h, "w": w, "x": x, "y": y},
        "fieldConfig": {"defaults": field_defaults,
                        "overrides": _overrides()},
        "options": {"reduceOptions": {"calcs": ["lastNotNull"]}, "textMode": "auto"},
        "targets": [_target(sql, fmt="table")],
    }


def tbl(pid: int, title: str, sql: str, desc: str = "",
        h: int = 9, w: int = 24, x: int = 0, y: int = 0) -> dict:
    return {
        "id": pid, "type": "table", "title": title, "description": desc,
        "datasource": DATASOURCE,
        "gridPos": {"h": h, "w": w, "x": x, "y": y},
        "fieldConfig": {"defaults": {"unit": "short", "noValue": "N/A", "decimals": 4}},
        "options": {"showHeader": True},
        "targets": [_target(sql, fmt="table")],
    }


def row(pid: int, title: str, y: int) -> dict:
    return {"id": pid, "type": "row", "title": title, "collapsed": False,
            "gridPos": {"h": 1, "w": 24, "x": 0, "y": y},
            "panels": []}


def vt(vid: str) -> str:
    """variant name lookup"""
    for v, name, _c in VARIANTS:
        if v == vid:
            return name
    return vid


# --------------------------------------------------------------------------
# shared SQL fragments
# --------------------------------------------------------------------------

# Latest confirmed mark price per symbol (MTM source: confirmed observations only).
MARK = f"""
latest_mark AS (
  SELECT DISTINCT ON (symbol) symbol, mark_price, observed_at
    FROM {S}.execution_observation
   WHERE mark_price IS NOT NULL
   ORDER BY symbol, observed_at DESC
)
"""

N_PER_VARIANT = f"""
SELECT p.variant_id,
       count(*) FILTER (WHERE p.status = 'CLOSED')                       AS closed,
       count(*) FILTER (WHERE p.status = 'OPEN')                         AS open_positions,
       count(*)                                                          AS entries,
       sum(p.net_pnl) FILTER (WHERE p.status = 'CLOSED')                 AS realized_net_pnl,
       sum(p.funding_paid)                                               AS funding,
       avg(p.net_pnl / NULLIF(p.risk_usdt, 0))
         FILTER (WHERE p.status = 'CLOSED')                              AS net_er,
       sum(p.net_pnl / NULLIF(p.risk_usdt, 0))
         FILTER (WHERE p.status = 'CLOSED')                              AS total_r
  FROM {S}.position_ledger p
 GROUP BY p.variant_id
"""


def build() -> dict:
    panels: list = []
    y = 0

    # ================= Overview =================
    panels.append(row(100, "Overview", y)); y += 1
    # one stat row per metric across variants, computed from a single query
    overview_metrics = [
        ("Activation state",
         f"SELECT variant_id, (SELECT status FROM {S}.activation) AS value "
         f"FROM {S}.virtual_balance ORDER BY 1", "Activation state контура (единый статус для всех вариантов)"),
        ("Initial balance",
         f"SELECT variant_id, {INITIAL_BALANCE} AS value FROM {S}.virtual_balance ORDER BY 1",
         "Замороженный начальный капитал (financials.initial_balance)"),
        ("Current virtual balance",
         f"SELECT variant_id, balance AS value FROM {S}.virtual_balance ORDER BY 1",
         "Текущий виртуальный баланс"),
        ("Realized Net PnL",
         f"SELECT variant_id, sum(net_pnl) AS value FROM {S}.position_ledger "
         f"WHERE status='CLOSED' GROUP BY 1 ORDER BY 1",
         "Σ net_pnl по закрытым позициям. close_leg_ledger НЕ суммируется вместе с ним."),
        ("Unrealized PnL (MTM)",
         f"WITH {MARK} SELECT p.variant_id, "
         f"sum((m.mark_price - p.entry_price) * p.remaining_size * -1) AS value "
         f"FROM {S}.position_ledger p JOIN latest_mark m ON m.symbol = p.symbol "
         f"WHERE p.status='OPEN' GROUP BY 1 ORDER BY 1",
         "Только подтверждённые наблюдения (mark_price IS NOT NULL). Нет наблюдения → строка не участвует."),
        ("Total entries",
         f"SELECT variant_id, count(*) AS value FROM {S}.admission_decision "
         f"WHERE status='ENTERED' GROUP BY 1 ORDER BY 1",
         "Принятые входы (status = ENTERED)"),
        ("Open positions",
         f"SELECT variant_id, count(*) AS value FROM {S}.position_ledger "
         f"WHERE status='OPEN' GROUP BY 1 ORDER BY 1", "Открытые позиции"),
        ("Closed positions",
         f"SELECT variant_id, count(*) AS value FROM {S}.position_ledger "
         f"WHERE status='CLOSED' GROUP BY 1 ORDER BY 1", "Закрытые позиции"),
        ("Pending events",
         f"SELECT variant_id, count(*) AS value FROM {S}.event_state "
         f"WHERE state='PENDING' GROUP BY 1 ORDER BY 1",
         "Очередь pending (event_state.state = PENDING)"),
    ]
    for i, (title, sql, desc) in enumerate(overview_metrics):
        panels.append(stat(200 + i, title, sql, desc, w=8, x=(i % 3) * 8, y=y))
        if i % 3 == 2:
            y += 4
    y += 4

    # ratio metrics — NULL on empty sample
    ratios = [
        ("Net E[R]",
         f"SELECT variant_id, avg(net_pnl / NULLIF(risk_usdt,0)) AS value "
         f"FROM {S}.position_ledger WHERE status='CLOSED' GROUP BY 1 ORDER BY 1",
         "Средний R на закрытый исход. NULL при пустой выборке — не 0."),
        ("Total R",
         f"SELECT variant_id, sum(net_pnl / NULLIF(risk_usdt,0)) AS value "
         f"FROM {S}.position_ledger WHERE status='CLOSED' GROUP BY 1 ORDER BY 1",
         "Σ R по закрытым исходам"),
        ("Profit Factor",
         f"SELECT variant_id, "
         f"sum(net_pnl) FILTER (WHERE net_pnl > 0) / "
         f"NULLIF(abs(sum(net_pnl) FILTER (WHERE net_pnl < 0)), 0) AS value "
         f"FROM {S}.position_ledger WHERE status='CLOSED' GROUP BY 1 ORDER BY 1",
         "Σ прибыли / |Σ убытка|. NULL при нулевом знаменателе."),
        ("Win Rate",
         f"SELECT variant_id, "
         f"count(*) FILTER (WHERE net_pnl > 0)::numeric / NULLIF(count(*), 0) AS value "
         f"FROM {S}.position_ledger WHERE status='CLOSED' GROUP BY 1 ORDER BY 1",
         "Доля победных исходов. НЕ используется как самостоятельный критерий успеха."),
        ("Capacity utilization",
         f"SELECT v.variant_id, "
         f"count(p.*) FILTER (WHERE p.status='OPEN')::numeric / {CAPACITY} AS value "
         f"FROM {S}.virtual_balance v LEFT JOIN {S}.position_ledger p ON p.variant_id = v.variant_id "
         f"GROUP BY v.variant_id ORDER BY 1",
         f"Открытые позиции / {CAPACITY}"),
        ("Max Drawdown (USDT)",
         f"WITH c AS (SELECT variant_id, entered_at, "
         f"sum(net_pnl) OVER (PARTITION BY variant_id ORDER BY entered_at "
         f"ROWS UNBOUNDED PRECEDING) AS eq FROM {S}.position_ledger WHERE status='CLOSED'), "
         f"d AS (SELECT variant_id, entered_at, "
         f"eq - max(eq) OVER (PARTITION BY variant_id ORDER BY entered_at "
         f"ROWS UNBOUNDED PRECEDING) AS dd FROM c) "
         f"SELECT variant_id, min(dd) AS value FROM d GROUP BY 1 ORDER BY 1",
         "Максимальная просадка реализованного equity в USDT"),
    ]
    for i, (title, sql, desc) in enumerate(ratios):
        panels.append(stat(210 + i, title, sql, desc, unit="short", w=8, x=(i % 3) * 8, y=y))
        if i % 3 == 2:
            y += 4
    y += 4

    # ================= Portfolio Comparison =================
    panels.append(row(300, "Portfolio Comparison", y)); y += 1
    comparison = [
        ("Realized balance curve",
         f"SELECT p.entered_at AS time, p.variant_id AS metric, "
         f"{INITIAL_BALANCE} + sum(p.net_pnl) OVER (PARTITION BY p.variant_id "
         f"ORDER BY p.entered_at ROWS UNBOUNDED PRECEDING) AS value "
         f"FROM {S}.position_ledger p WHERE p.status='CLOSED' AND $__timeFilter(p.entered_at) "
         f"ORDER BY 1", "Все 4 варианта на общей временной шкале", "currencyUSD"),
        ("Cumulative Net PnL",
         f"SELECT p.entered_at AS time, p.variant_id AS metric, "
         f"sum(p.net_pnl) OVER (PARTITION BY p.variant_id ORDER BY p.entered_at "
         f"ROWS UNBOUNDED PRECEDING) AS value "
         f"FROM {S}.position_ledger p WHERE p.status='CLOSED' AND $__timeFilter(p.entered_at) "
         f"ORDER BY 1", "Кумулятивный Net PnL", "currencyUSD"),
        ("Cumulative Total R",
         f"SELECT p.entered_at AS time, p.variant_id AS metric, "
         f"sum(p.net_pnl / NULLIF(p.risk_usdt,0)) OVER (PARTITION BY p.variant_id "
         f"ORDER BY p.entered_at ROWS UNBOUNDED PRECEDING) AS value "
         f"FROM {S}.position_ledger p WHERE p.status='CLOSED' AND $__timeFilter(p.entered_at) "
         f"ORDER BY 1", "Кумулятивный R", "short"),
        ("Mark-to-market equity curve",
         f"WITH {MARK} SELECT o.observed_at AS time, p.variant_id AS metric, "
         f"{INITIAL_BALANCE} + sum(COALESCE(x.net_pnl,0) + "
         f"CASE WHEN p.status='OPEN' THEN (m.mark_price - p.entry_price) * p.remaining_size * -1 ELSE 0 END) "
         f"OVER (PARTITION BY p.variant_id ORDER BY o.observed_at ROWS UNBOUNDED PRECEDING) AS value "
         f"FROM {S}.position_ledger p "
         f"LEFT JOIN {S}.position_ledger x ON x.position_key = p.position_key AND x.status='CLOSED' "
         f"JOIN latest_mark m ON m.symbol = p.symbol "
         f"JOIN {S}.execution_observation o ON o.symbol = p.symbol AND o.mark_price IS NOT NULL "
         f"WHERE $__timeFilter(o.observed_at) ORDER BY 1",
         "MTM строится ТОЛЬКО по подтверждённым наблюдениям (mark_price IS NOT NULL). "
         "Синтез цен запрещён.", "currencyUSD"),
        ("Drawdown (USDT)",
         f"WITH c AS (SELECT p.variant_id, p.entered_at, "
         f"sum(p.net_pnl) OVER (PARTITION BY p.variant_id ORDER BY p.entered_at "
         f"ROWS UNBOUNDED PRECEDING) AS eq FROM {S}.position_ledger p "
         f"WHERE p.status='CLOSED' AND $__timeFilter(p.entered_at)), "
         f"d AS (SELECT variant_id, entered_at, "
         f"eq - max(eq) OVER (PARTITION BY variant_id ORDER BY entered_at "
         f"ROWS UNBOUNDED PRECEDING) AS dd FROM c) "
         f"SELECT entered_at AS time, variant_id AS metric, dd AS value FROM d ORDER BY 1",
         "Просадка в USDT", "currencyUSD"),
        ("Running Net E[R]",
         f"SELECT p.entered_at AS time, p.variant_id AS metric, "
         f"avg(p.net_pnl / NULLIF(p.risk_usdt,0)) OVER (PARTITION BY p.variant_id "
         f"ORDER BY p.entered_at ROWS UNBOUNDED PRECEDING) AS value "
         f"FROM {S}.position_ledger p WHERE p.status='CLOSED' AND $__timeFilter(p.entered_at) "
         f"ORDER BY 1", "Бегущее среднее R; NULL до первого завершённого исхода", "short"),
        ("Closed deals per day",
         f"SELECT date_trunc('day', p.closed_at) AS time, p.variant_id AS metric, count(*) AS value "
         f"FROM {S}.position_ledger p WHERE p.status='CLOSED' AND $__timeFilter(p.closed_at) "
         f"GROUP BY 1,2 ORDER BY 1",
         "Закрытые сделки по дням", "short", False),
        ("PnL per source event",
         f"SELECT date_trunc('day', p.entered_at) AS time, p.variant_id AS metric, "
         f"sum(p.net_pnl) / NULLIF(count(DISTINCT p.source_event_key), 0) AS value "
         f"FROM {S}.position_ledger p WHERE p.status='CLOSED' AND $__timeFilter(p.entered_at) "
         f"GROUP BY 1,2 ORDER BY 1",
         "PnL на исходное событие", "currencyUSD"),
    ]
    for i, item in enumerate(comparison):
        title, sql, desc, unit = item[0], item[1], item[2], item[3]
        lines = item[4] if len(item) > 4 else True
        panels.append(ts(310 + i, title, sql, desc, unit=unit, y=y, lines=lines))
        y += 8

    # ================= Accumulation Monitoring =================
    panels.append(row(400, "Accumulation Monitoring", y)); y += 1
    panels.append(stat(410, "Activation date",
                       f"SELECT to_char(freeze_ts AT TIME ZONE 'UTC', "
                       f"'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"') AS value "
                       f"FROM {S}.activation",
                       "Момент авторизованной активации (freeze_ts) — полный "
                       "ISO-8601 UTC с микросекундами и Z. Issue #359: панель "
                       "раньше теряла микросекунды и таймзону.",
                       unit="string", decimals=None, w=8, y=y))
    panels.append(stat(411, "Days since activation",
                       f"SELECT round(extract(epoch FROM (now() - freeze_ts)) "
                       f"/ 86400.0, 2) AS value FROM {S}.activation",
                       "Дробное число дней с момента активации (без округления "
                       "вниз). NULL (нет активации) показывается как N/A и "
                       "никогда не как 0.",
                       unit="d", decimals=2, w=8, x=8, y=y))
    panels.append(stat(412, "Source events captured",
                       f"SELECT count(*) AS value FROM {S}.source_event",
                       "Всего захвачено исходных событий", w=8, x=16, y=y))
    y += 4
    panels.append(tbl(420, "Accumulation rate and checkpoint projection",
                      f"WITH base AS (SELECT freeze_ts FROM {S}.activation), "
                      f"e AS (SELECT variant_id, count(*) AS entries, "
                      f"count(*) FILTER (WHERE status='CLOSED') AS closed "
                      f"FROM {S}.position_ledger GROUP BY 1), "
                      f"r AS (SELECT variant_id, "
                      f"count(*) FILTER (WHERE closed_at >= now() - interval '7 days') AS d7, "
                      f"count(*) FILTER (WHERE closed_at >= now() - interval '14 days') AS d14, "
                      f"count(*) FILTER (WHERE closed_at < now() - interval '14 days') AS older "
                      f"FROM {S}.position_ledger WHERE status='CLOSED' GROUP BY 1) "
                      f"SELECT COALESCE(e.variant_id, r.variant_id) AS \"Variant\", "
                      f"COALESCE(e.entries, 0) AS \"Entries\", COALESCE(e.closed, 0) AS \"Closed\", "
                      f"COALESCE(r.d7, 0) AS \"Closed 7d\", COALESCE(r.d14, 0) AS \"Closed 14d\", "
                      f"round(COALESCE(r.d14,0) / 14.0, 3) AS \"Rate / day\", "
                      f"CASE WHEN COALESCE(r.d14,0) > 0 "
                      f"THEN round((50 - COALESCE(e.closed,0)) / (r.d14/14.0)) "
                      f"ELSE NULL END AS \"Days to 50 closed\", "
                      f"CASE WHEN COALESCE(r.d14,0) > 0 "
                      f"THEN round((100 - COALESCE(e.closed,0)) / (r.d14/14.0)) "
                      f"ELSE NULL END AS \"Days to 100 closed\", "
                      f"CASE WHEN COALESCE(r.d14,0) > 0 "
                      f"THEN round((300 - COALESCE(e.closed,0)) / (r.d14/14.0)) "
                      f"ELSE NULL END AS \"Days to 300 closed\" "
                      f"FROM e FULL OUTER JOIN r ON r.variant_id = e.variant_id ORDER BY 1",
                      "Прогноз достижения контрольных точек по ФАКТИЧЕСКОМУ темпу за 14 дней. "
                      "Достижение контрольной точки НЕ является подтверждением торгового преимущества.", y=y))
    y += 9
    panels.append(tbl(421, "A_CONTROL checkpoints (10 / 50 / 100 / 300)",
                      f"WITH a AS (SELECT count(*) FILTER (WHERE true) AS entries, "
                      f"count(*) FILTER (WHERE status='CLOSED') AS closed "
                      f"FROM {S}.position_ledger WHERE variant_id='A') "
                      f"SELECT '10 entries (technical)' AS \"Checkpoint\", "
                      f"CASE WHEN a.entries >= 10 THEN 'REACHED' ELSE 'pending' END AS \"Status\", "
                      f"a.entries AS \"Current\" FROM a "
                      f"UNION ALL SELECT '50 closed (operational)', "
                      f"CASE WHEN a.closed >= 50 THEN 'REACHED' ELSE 'pending' END, a.closed FROM a "
                      f"UNION ALL SELECT '100 closed (intermediate)', "
                      f"CASE WHEN a.closed >= 100 THEN 'REACHED' ELSE 'pending' END, a.closed FROM a "
                      f"UNION ALL SELECT '300 closed (extended)', "
                      f"CASE WHEN a.closed >= 300 THEN 'REACHED' ELSE 'pending' END, a.closed FROM a "
                      f"UNION ALL SELECT 'J: 50 closed (diagnostic)', "
                      f"CASE WHEN (SELECT count(*) FROM {S}.position_ledger "
                      f"WHERE variant_id='J' AND status='CLOSED') >= 50 THEN 'REACHED' ELSE 'pending' END, "
                      f"(SELECT count(*) FROM {S}.position_ledger WHERE variant_id='J' AND status='CLOSED') "
                      f"UNION ALL SELECT 'J: 100 closed (diagnostic)', "
                      f"CASE WHEN (SELECT count(*) FROM {S}.position_ledger "
                      f"WHERE variant_id='J' AND status='CLOSED') >= 100 THEN 'REACHED' ELSE 'pending' END, "
                      f"(SELECT count(*) FROM {S}.position_ledger WHERE variant_id='J' AND status='CLOSED')",
                      "N = 300 закрытых Control НЕ является автоматически достаточным для финальной оценки. "
                      "Минимальное число завершённых исходов J отслеживается отдельно. "
                      "Календарные контрольные даты: 2026-12-25 (темп), 2027-01-10 (сравнительный анализ).", y=y))
    y += 9

    # ================= Source & Admission =================
    panels.append(row(500, "Source & Admission", y)); y += 1
    panels.append(stat(510, "Captured source events",
                       f"SELECT count(*) AS value FROM {S}.source_event",
                       "Захвачено исходных событий", w=6, y=y))
    panels.append(stat(511, "Source delivery completeness",
                       f"SELECT round((SELECT count(*) FROM {S}.source_event)::numeric / "
                       f"NULLIF((SELECT count(*) FROM dds.me_long_v2_inverse_short_oos2_v2_event "
                       f"WHERE capture_route='PRE_FILTER_SOURCE' "
                       f"AND signal_time >= (SELECT freeze_ts FROM {S}.activation)), 0), 4) AS value",
                       "Доля доставленных относительно upstream PRE_FILTER_SOURCE. NULL при пустом окне.", w=6, x=6, y=y))
    panels.append(stat(512, "Pending queue",
                       f"SELECT count(*) AS value FROM {S}.event_state WHERE state='PENDING'",
                       "Очередь pending", w=6, x=12, y=y))
    panels.append(stat(513, "Redeliveries",
                       f"SELECT sum(redelivery_count) AS value FROM {S}.source_event",
                       "Суммарное число повторных доставок (идемпотентно)", w=6, x=18, y=y))
    y += 4
    panels.append(ts(520, "Distributed events per variant",
                     f"SELECT e.last_attempt_no AS time, e.variant_id AS metric, count(*) AS value "
                     f"FROM {S}.event_state e WHERE $__timeFilter(e.updated_at) "
                     f"GROUP BY 1,2 ORDER BY 1",
                     "Распределение событий по A/C/J/K", "short"))
    y += 8
    panels.append(ts(521, "Admission dispositions (actual implementation statuses)",
                     f"SELECT d.decided_at AS time, d.status AS metric, count(*) AS value "
                     f"FROM {S}.admission_decision d WHERE $__timeFilter(d.decided_at) "
                     f"GROUP BY 1,2 ORDER BY 1",
                     "Фактические статусы admission_decision: ENTERED, FILTER_REJECTED, "
                     "SOURCE_BLOCKED, CAPACITY_PENDING, SYMBOL_REJECTED, EXPIRED, CAPACITY_REJECTED. "
                     "COOLDOWN_REJECTED отображается как SYMBOL_REJECTED (см. status_reason); "
                     "TTL_EXPIRED — как EXPIRED; CAPACITY_DEFERRED — как CAPACITY_PENDING.", "short"))
    y += 8
    panels.append(tbl(530, "Decision matrix — A/C/J/K per common source identity",
                      f"SELECT s.source_event_key AS \"Source event\", s.symbol AS \"Symbol\", "
                      f"max(d.status) FILTER (WHERE d.variant_id='A') AS \"{vt('A')}\", "
                      f"max(d.status) FILTER (WHERE d.variant_id='C') AS \"{vt('C')}\", "
                      f"max(d.status) FILTER (WHERE d.variant_id='J') AS \"{vt('J')}\", "
                      f"max(d.status) FILTER (WHERE d.variant_id='K') AS \"{vt('K')}\" "
                      f"FROM {S}.source_event s LEFT JOIN {S}.admission_decision d "
                      f"ON d.source_event_key = s.source_event_key "
                      f"WHERE $__timeFilter(s.captured_at) "
                      f"GROUP BY s.source_event_key, s.symbol ORDER BY min(s.captured_at) DESC LIMIT 200",
                      "Матрица решений по общей source identity. Пустая ячейка = решение ещё не принято.", y=y))
    y += 9

    # ================= Position Monitoring =================
    panels.append(row(600, "Position Monitoring", y)); y += 1
    panels.append(tbl(610, "Open positions",
                      f"WITH {MARK} SELECT p.variant_id AS \"Variant\", p.symbol AS \"Symbol\", "
                      f"d.market_regime AS \"Market regime\", p.entered_at AS \"Entry time\", "
                      f"p.entry_price AS \"Entry price\", m.mark_price AS \"Current mark price\", "
                      f"f.signal_age_sec AS \"Signal age (s)\", f.vwap120_distance_pct AS \"VWAP120 distance %\", "
                      f"f.upper_wick_ratio AS \"Upper wick ratio\", "
                      f"p.entry_price * 0.96 AS \"SL\", p.entry_price * 1.08 AS \"TP1\", "
                      f"p.entry_price * 1.12 AS \"TP2\", p.entry_price * 1.16 AS \"TP3\", "
                      f"(SELECT count(*) FROM {S}.close_leg_ledger l WHERE l.position_key = p.position_key) "
                      f"AS \"Executed TP stages\", p.remaining_size AS \"Remaining qty\", "
                      f"CASE WHEN m.mark_price IS NOT NULL "
                      f"THEN (m.mark_price - p.entry_price) * p.remaining_size * -1 ELSE NULL END "
                      f"AS \"Unrealized PnL\", "
                      f"COALESCE((SELECT sum(l.net_pnl) FROM {S}.close_leg_ledger l "
                      f"WHERE l.position_key = p.position_key), 0) AS \"Realized partial PnL\", "
                      f"p.funding_paid AS \"Funding\", "
                      f"extract(epoch FROM (now() - p.entered_at)) / 3600 AS \"Holding (h)\", "
                      f"p.deadline_at AS \"Deadline\" "
                      f"FROM {S}.position_ledger p "
                      f"LEFT JOIN latest_mark m ON m.symbol = p.symbol "
                      f"LEFT JOIN {S}.feature_snapshot f ON f.source_event_key = p.source_event_key "
                      f"AND f.variant_id = p.variant_id "
                      f"LEFT JOIN {S}.diagnostic_feature d ON d.source_event_key = p.source_event_key "
                      f"AND d.variant_id = p.variant_id "
                      f"WHERE p.status='OPEN' ORDER BY p.entered_at DESC",
                      "SL/TP1/TP2/TP3 вычисляются от entry_price по замороженной лестнице "
                      "(4.0% / 8.0% / 12.0% / 16.0%). Unrealized PnL = NULL, если нет подтверждённого mark_price.", y=y))
    y += 9
    panels.append(tbl(620, "Closed positions",
                      f"SELECT p.variant_id AS \"Variant\", p.symbol AS \"Symbol\", "
                      f"p.entered_at AS \"Entered at\", p.closed_at AS \"Closed at\", "
                      f"p.exit_reason AS \"Exit reason\", f.signal_age_sec AS \"Signal age (s)\", "
                      f"f.vwap120_distance_pct AS \"VWAP120 distance %\", f.upper_wick_ratio AS \"Upper wick ratio\", "
                      f"COALESCE((SELECT sum(l.gross_pnl) FROM {S}.close_leg_ledger l "
                      f"WHERE l.position_key = p.position_key), 0) AS \"Gross PnL\", "
                      f"COALESCE((SELECT sum(l.exit_fee) FROM {S}.close_leg_ledger l "
                      f"WHERE l.position_key = p.position_key), 0) + p.entry_fee AS \"Fees\", "
                      f"COALESCE((SELECT sum(l.exit_slippage) FROM {S}.close_leg_ledger l "
                      f"WHERE l.position_key = p.position_key), 0) + p.entry_slippage AS \"Slippage\", "
                      f"p.funding_paid AS \"Funding\", p.net_pnl AS \"Net PnL\", "
                      f"p.net_pnl / NULLIF(p.risk_usdt, 0) AS \"Net R\", "
                      f"CASE WHEN p.net_pnl > 0 THEN 'WIN' WHEN p.net_pnl < 0 THEN 'LOSS' "
                      f"ELSE 'BREAKEVEN' END AS \"Result\" "
                      f"FROM {S}.position_ledger p "
                      f"LEFT JOIN {S}.feature_snapshot f ON f.source_event_key = p.source_event_key "
                      f"AND f.variant_id = p.variant_id "
                      f"WHERE p.status='CLOSED' AND $__timeFilter(p.closed_at) ORDER BY p.closed_at DESC",
                      "Net PnL берётся из position_ledger (без двойного учёта частичных закрытий).", y=y))
    y += 9

    # ================= Feature & Market Analysis =================
    panels.append(row(700, "Feature & Market Analysis (analytical only)", y)); y += 1
    panels.append(tbl(710, "Slices — N / Win Rate / Net E[R] / Total R / Net PnL",
                      f"WITH s AS (SELECT p.variant_id, p.net_pnl, p.risk_usdt, "
                      f"CASE WHEN f.vwap120_distance_pct IS NULL THEN 'N/A' "
                      f"WHEN f.vwap120_distance_pct < -0.10 THEN '< -0.10%' "
                      f"WHEN f.vwap120_distance_pct < 0 THEN '-0.10..0%' "
                      f"WHEN f.vwap120_distance_pct < 0.10 THEN '0..0.10%' ELSE '>= 0.10%' END AS vwap_b, "
                      f"CASE WHEN f.upper_wick_ratio IS NULL THEN 'N/A' "
                      f"WHEN f.upper_wick_ratio < 0.2 THEN '< 0.2' WHEN f.upper_wick_ratio < 0.5 THEN '0.2..0.5' "
                      f"ELSE '>= 0.5' END AS wick_b, "
                      f"CASE WHEN f.signal_age_sec IS NULL THEN 'N/A' "
                      f"WHEN f.signal_age_sec < 60 THEN '< 60s' WHEN f.signal_age_sec < 300 THEN '60..300s' "
                      f"ELSE '>= 300s' END AS age_b, "
                      f"COALESCE(d.market_regime,'N/A') AS regime, COALESCE(d.asset_class,'N/A') AS aclass, "
                      f"COALESCE(d.trading_session,'N/A') AS session, p.symbol, "
                      f"to_char(p.entered_at, 'IYYY-IWW') AS week "
                      f"FROM {S}.position_ledger p "
                      f"LEFT JOIN {S}.feature_snapshot f ON f.source_event_key=p.source_event_key "
                      f"AND f.variant_id=p.variant_id "
                      f"LEFT JOIN {S}.diagnostic_feature d ON d.source_event_key=p.source_event_key "
                      f"AND d.variant_id=p.variant_id WHERE p.status='CLOSED'), "
                      f"g AS (SELECT 'VWAP120 distance' AS slice, vwap_b AS grp, * FROM s "
                      f"UNION ALL SELECT 'Upper Wick Ratio', wick_b, * FROM s "
                      f"UNION ALL SELECT 'Signal Age', age_b, * FROM s "
                      f"UNION ALL SELECT 'Market Regime', regime, * FROM s "
                      f"UNION ALL SELECT 'Asset Class', aclass, * FROM s "
                      f"UNION ALL SELECT 'Trading Session', session, * FROM s "
                      f"UNION ALL SELECT 'Symbol', symbol, * FROM s "
                      f"UNION ALL SELECT 'Calendar Week', week, * FROM s) "
                      f"SELECT slice AS \"Slice\", grp AS \"Group\", count(*) AS \"N\", "
                      f"round(count(*) FILTER (WHERE net_pnl > 0)::numeric / NULLIF(count(*),0), 4) "
                      f"AS \"Win Rate\", "
                      f"round(avg(net_pnl / NULLIF(risk_usdt,0)), 4) AS \"Net E[R]\", "
                      f"round(sum(net_pnl / NULLIF(risk_usdt,0)), 4) AS \"Total R\", "
                      f"round(sum(net_pnl), 4) AS \"Net PnL\" "
                      f"FROM g GROUP BY 1,2 ORDER BY 1, 5 DESC NULLS LAST",
                      "Размер выборки N показан для КАЖДОЙ статистики. "
                      "Визуализация НЕ является механизмом изменения торговых фильтров.", y=y))
    y += 9

    # ================= Paired Comparison =================
    panels.append(row(800, "Paired Comparison", y)); y += 1
    pairs = [("J", "A", "PRIMARY hypothesis: J vs A"),
             ("C", "A", "Secondary: C vs A"),
             ("J", "C", "Secondary: J vs C"),
             ("K", "C", "Secondary: K vs C")]
    for i, (l, r, note) in enumerate(pairs):
        ln, rn = vt(l), vt(r)
        sql = (
            f"WITH le AS (SELECT source_event_key, status "
            f"FROM {S}.admission_decision WHERE variant_id='{l}'), "
            f"rj AS (SELECT source_event_key, status "
            f"FROM {S}.admission_decision WHERE variant_id='{r}'), "
            f"lp AS (SELECT source_event_key, net_pnl, risk_usdt FROM {S}.position_ledger "
            f"WHERE variant_id='{l}' AND status='CLOSED'), "
            f"rp AS (SELECT source_event_key, net_pnl, risk_usdt FROM {S}.position_ledger "
            f"WHERE variant_id='{r}' AND status='CLOSED') "
            f"SELECT '{ln} vs {rn}' AS \"Pair\", "
            f"(SELECT count(*) FROM le) AS \"Common source events\", "
            f"(SELECT count(*) FROM le JOIN rj USING (source_event_key) "
            f"WHERE le.status='ENTERED' AND rj.status='ENTERED') AS \"Accepted by both\", "
            f"(SELECT count(*) FROM le LEFT JOIN rj USING (source_event_key) "
            f"WHERE le.status='ENTERED' AND (rj.status IS NULL OR rj.status <> 'ENTERED')) "
            f"AS \"Accepted only by {ln}\", "
            f"(SELECT count(*) FROM rj LEFT JOIN le USING (source_event_key) "
            f"WHERE rj.status='ENTERED' AND (le.status IS NULL OR le.status <> 'ENTERED')) "
            f"AS \"Accepted only by {rn}\", "
            f"(SELECT count(*) FROM le JOIN rj USING (source_event_key) "
            f"WHERE le.status <> 'ENTERED' AND rj.status <> 'ENTERED') AS \"Rejected by both\", "
            f"(SELECT count(*) FROM lp JOIN rp USING (source_event_key)) AS \"Common completed outcomes\", "
            f"(SELECT round(sum(lp.net_pnl - rp.net_pnl), 4) FROM lp JOIN rp USING (source_event_key)) "
            f"AS \"Net PnL difference\", "
            f"(SELECT round(sum(lp.net_pnl/NULLIF(lp.risk_usdt,0) - rp.net_pnl/NULLIF(rp.risk_usdt,0)), 4) "
            f"FROM lp JOIN rp USING (source_event_key)) AS \"Total R difference\", "
            f"(SELECT round(sum(lp.net_pnl - rp.net_pnl) / NULLIF(count(*),0), 4) "
            f"FROM lp JOIN rp USING (source_event_key)) AS \"PnL per source event difference\""
        )
        panels.append(tbl(810 + i, f"{ln} vs {rn}", sql,
                          "Разности считаются ТОЛЬКО по общим завершённым исходам "
                          "(common completed outcomes). Отсутствующий или незавершённый outcome "
                          "НЕ приравнивается к нулю. " + note, h=6, y=y))
        y += 6

    # ================= Runtime Health =================
    panels.append(row(900, "Runtime Health", y)); y += 1
    panels.append(stat(910, "Activation gate",
                       f"SELECT status AS value FROM {S}.activation",
                       "Состояние активации контура", w=6, y=y))
    panels.append(stat(911, "Last successful cycle",
                       f"SELECT max(updated_at) AS value FROM {S}.event_state",
                       "Последнее обновление durable-курсора", w=6, x=6, y=y))
    panels.append(stat(912, "Last captured source event",
                       f"SELECT max(captured_at) AS value FROM {S}.source_event",
                       "Последний захваченный исход", w=6, x=12, y=y))
    panels.append(stat(913, "Source capture lag (h)",
                       f"SELECT round(extract(epoch FROM (now() - max(captured_at))) / 3600, 2) AS value "
                       f"FROM {S}.source_event",
                       "Задержка захвата. Низкая частота сигналов САМА ПО СЕБЕ не означает "
                       "неисправность рантайма.", w=6, x=18, y=y))
    y += 4
    panels.append(tbl(920, "Durable cursor state / recovery",
                      f"SELECT e.variant_id AS \"Variant\", e.state AS \"Cursor state\", "
                      f"e.last_attempt_no AS \"Last attempt\", e.updated_at AS \"Updated at\", "
                      f"v.balance AS \"Balance\" "
                      f"FROM {S}.event_state e LEFT JOIN {S}.virtual_balance v ON v.variant_id = e.variant_id "
                      f"ORDER BY e.variant_id",
                      "Состояние долговременных курсоров; recovery читает их при рестарте.", y=y))
    y += 6
    panels.append(tbl(930, "Funding obligations",
                      f"SELECT variant_id AS \"Variant\", sum(funding_paid) AS \"Funding paid (signed)\", "
                      f"sum(funding_periods_charged) AS \"Periods charged\" "
                      f"FROM {S}.position_ledger GROUP BY 1 ORDER BY 1",
                      "funding_paid ЗНАКОВЫЙ (может быть отрицательным). "
                      "Ограничение БД — только funding_periods_charged >= 0.", y=y))
    y += 6
    panels.append(tbl(940, "Reconciliation errors (must be empty)",
                      f"SELECT 'closed with remaining_size <> 0' AS check_name, count(*) AS n "
                      f"FROM {S}.position_ledger WHERE status='CLOSED' AND remaining_size <> 0 "
                      f"UNION ALL SELECT 'legs sum <> position_size', count(*) FROM ("
                      f"SELECT p.position_key FROM {S}.position_ledger p "
                      f"JOIN {S}.close_leg_ledger l ON l.position_key = p.position_key "
                      f"WHERE p.status='CLOSED' GROUP BY p.position_key, p.position_size "
                      f"HAVING sum(l.quantity) <> p.position_size) x "
                      f"UNION ALL SELECT 'more than one position per source_event_key', count(*) FROM ("
                      f"SELECT source_event_key FROM {S}.position_ledger GROUP BY 1 HAVING count(*) > 1) y "
                      f"UNION ALL SELECT 'balance reconstruction mismatch', count(*) FROM ("
                      f"SELECT v.variant_id FROM {S}.virtual_balance v "
                      f"JOIN {S}.position_ledger p ON p.variant_id = v.variant_id AND p.status='CLOSED' "
                      f"GROUP BY v.variant_id, v.balance "
                      f"HAVING v.balance <> {INITIAL_BALANCE} + sum(p.net_pnl)) z",
                      "Инварианты ledger. Должны быть равны 0. Тот же набор, что в "
                      "reconciliation.py и 10_monitoring_sql.md §8.", y=y))
    y += 9
    panels.append(stat(950, "Storage utilization",
                       f"SELECT pg_total_relation_size('{S}.position_ledger') AS value",
                       "Размер таблицы position_ledger, байты", unit="bytes", w=8, y=y))
    panels.append(stat(951, "Protocol fingerprint",
                       f"SELECT protocol_fingerprint AS value FROM {S}.activation",
                       "Замороженный отпечаток протокола", w=8, x=8, y=y))
    panels.append(stat(952, "Observation capture coverage",
                       f"SELECT round(count(DISTINCT position_key)::numeric / "
                       f"NULLIF((SELECT count(*) FROM {S}.position_ledger), 0), 4) AS value "
                       f"FROM {S}.execution_observation WHERE position_key IS NOT NULL",
                       "Доля позиций, для которых есть подтверждённые наблюдения", w=8, x=16, y=y))
    y += 4

    # ================= Source Capture Health (Issue #359) =================
    # The dashboard must NEVER render healthy while upstream events exist but
    # none of them persist (the incident: 21 upstream rows, 0 source_event).
    panels.append(row(955, "Source Capture Health", y)); y += 1
    upstream_eligible = (
        f"SELECT count(*) AS value FROM dds.me_long_v2_inverse_short_oos2_v2_event "
        f"WHERE capture_route='PRE_FILTER_SOURCE' "
        f"AND signal_time > (SELECT freeze_ts FROM {S}.activation) "
        f"AND $__timeFilter(captured_at)")
    upstream_window = (
        f"SELECT count(*) FROM dds.me_long_v2_inverse_short_oos2_v2_event "
        f"WHERE capture_route='PRE_FILTER_SOURCE' "
        f"AND signal_time > (SELECT freeze_ts FROM {S}.activation) "
        f"AND $__timeFilter(captured_at)")
    panels.append(stat(960, "Upstream eligible events", upstream_eligible,
                       "PRE_FILTER_SOURCE строки upstream ПОСЛЕ freeze_ts "
                       "(правомочные события окна).", w=6, y=y))
    panels.append(stat(961, "Persisted source events",
                       f"SELECT count(*) AS value FROM {S}.source_event "
                       f"WHERE $__timeFilter(captured_at)",
                       "События, реально сохранённые в source_event "
                       "(пережившие рестарты).", w=6, x=6, y=y))
    panels.append(stat(962, "Missing source events",
                       f"SELECT count(*) AS value FROM "
                       f"dds.me_long_v2_inverse_short_oos2_v2_event u "
                       f"WHERE u.capture_route='PRE_FILTER_SOURCE' "
                       f"AND u.signal_time > (SELECT freeze_ts FROM {S}.activation) "
                       f"AND $__timeFilter(u.captured_at) "
                       f"AND NOT EXISTS (SELECT 1 FROM {S}.source_event s "
                       f"WHERE s.source_identity = u.event_key)",
                       "Правомочные события upstream без строки source_event — "
                       "пропуски захвата (инцидент Issue #359).", w=6, x=12, y=y))
    panels.append(stat(963, "Source capture coverage (lifetime)",
                       f"SELECT round((SELECT count(*) FROM {S}.source_event "
                       f"WHERE captured_at >= (SELECT freeze_ts FROM {S}.activation)"
                       f")::numeric "
                       f"/ NULLIF((SELECT count(*) FROM "
                       f"dds.me_long_v2_inverse_short_oos2_v2_event "
                       f"WHERE capture_route='PRE_FILTER_SOURCE' "
                       f"AND signal_time > (SELECT freeze_ts FROM {S}.activation)"
                       f"), 0), 4) AS value",
                       "Lifetime-полнота захвата: всё с freeze_ts. NULL при "
                       "пустом окне (не 0). Для post-fix окна см. раздел "
                       "Post-Fix Accumulation.", w=6, x=18, y=y))
    y += 4
    panels.append(stat(964, "Cursor lag (h)",
                       f"SELECT round(extract(epoch FROM (now() - max("
                       f"(split_part(substring(e.source_event_key from 11), "
                       f"'|', 1))::timestamptz))) / 3600, 2) AS value "
                       f"FROM {S}.event_state e "
                       f"WHERE e.source_event_key ~ '^__CURSOR__:[0-9]{{4}}-'",
                       "Возраст durable-курсора захвата (capture-order "
                       "checkpoint). Останавливается при удержании курсора на "
                       "нескольких неудачных событиях.", w=6, y=y))
    panels.append(stat(965, "Source capture failures",
                       f"SELECT count(*) AS value FROM {S}.source_disposition "
                       f"WHERE retryable AND $__timeFilter(recorded_at)",
                       "Retryable-отказы захвата (PERSIST/DISTRIBUTE/POLL "
                       "FAILED) — событие удержано и повторяется, никогда не "
                       "теряется молча.", w=6, x=6, y=y))
    panels.append(stat(966, "Runtime restart count",
                       f"SELECT count(*) AS value FROM {S}.runtime_run "
                       f"WHERE $__timeFilter(started_at)",
                       "Число стартов процесса рантайма (runtime_run). "
                       "FIX_DEPLOY_TS виден как первый запуск с новой "
                       "implementation revision.", w=6, x=12, y=y))
    panels.append(stat(967, "Last successful source capture",
                       f"SELECT max(captured_at) AS value FROM {S}.source_event",
                       "Момент последнего успешно сохранённого исходного "
                       "события.", unit="dateTimeAsIso", decimals=None,
                       w=6, x=18, y=y))
    y += 4
    panels.append(stat(968, "Source capture health",
                       f"SELECT CASE "
                       f"WHEN EXISTS (SELECT 1 FROM {S}.source_disposition d "
                       f"WHERE d.retryable AND d.recorded_at > now() "
                       f"- interval '6 hours') "
                       f"THEN 'SOURCE_CAPTURE_FAILED' "
                       f"WHEN EXISTS (SELECT 1 FROM "
                       f"dds.me_long_v2_inverse_short_oos2_v2_event u "
                       f"WHERE u.capture_route='PRE_FILTER_SOURCE' "
                       f"AND u.signal_time > (SELECT freeze_ts FROM {S}.activation)) "
                       f"AND NOT EXISTS (SELECT 1 FROM {S}.source_event) "
                       f"THEN 'SOURCE_COVERAGE_DEGRADED' "
                       f"WHEN NOT EXISTS (SELECT 1 FROM {S}.source_event) "
                       f"THEN 'WAITING_FOR_SOURCE' "
                       f"ELSE 'HEALTHY' END AS value",
                       "HEALTHY возможен ТОЛЬКО когда захвачено хотя бы одно "
                       "событие и нет активных отказов. Если upstream-события "
                       "есть, а source_event пуст — статус "
                       "SOURCE_COVERAGE_DEGRADED (симптом инцидента), никогда "
                       "не HEALTHY. Допустимые статусы: HEALTHY / "
                       "WAITING_FOR_SOURCE / SOURCE_CAPTURE_FAILED / "
                       "SOURCE_COVERAGE_DEGRADED.",
                       unit="string", decimals=None, w=8, y=y))
    panels.append(stat(969, "Missing vs persisted (readable check)",
                       f"SELECT (SELECT count(*) FROM {S}.source_event) "
                       f"AS captured, "
                       f"({upstream_window}) AS eligible, "
                       f"count(*) AS dispositioned FROM {S}.source_disposition",
                       "Три счётчика рядом: captured + dispositioned должны "
                       "покрывать eligible (нет молчаливой потери событий).",
                       w=8, x=8, y=y))
    panels.append(stat(972, "Active held events (retryable)",
                       f"SELECT count(DISTINCT d.event_key) AS value "
                       f"FROM {S}.source_disposition d WHERE d.retryable "
                       f"AND d.recorded_at > now() - interval '6 hours'",
                       "События, удерживаемые курсором из-за активного "
                       "отказа: они повторяются до успеха, без скрытого "
                       "пропуска.", w=8, x=16, y=y))
    y += 4
    panels.append(tbl(970, "Capture dispositions (frozen accounting)",
                      f"SELECT d.disposition AS \"Disposition\", "
                      f"d.retryable AS \"Retryable\", count(*) AS \"Events\", "
                      f"sum(d.attempts) AS \"Attempts\", "
                      f"max(d.recorded_at) AS \"Last seen at\" "
                      f"FROM {S}.source_disposition d "
                      f"GROUP BY 1, 2 ORDER BY 3 DESC",
                      "Каждое непersisted-событие имеет строку disposition: "
                      "нет молчаливой потери событий.", y=y))
    y += 6
    panels.append(tbl(971, "Transport cursor state (capture-order)",
                      f"SELECT e.variant_id AS \"Variant\", "
                      f"split_part(substring(e.source_event_key from 11), "
                      f"'|', 1)::timestamptz AS \"Cursor time\", "
                      f"split_part(substring(e.source_event_key from 11), "
                      f"'|', 2) AS \"Last event key\", "
                      f"e.updated_at AS \"Written at\" "
                      f"FROM {S}.event_state e "
                      f"WHERE e.source_event_key ~ '^__CURSOR__:[0-9]{{4}}-' "
                      f"ORDER BY 1",
                      "Состояние durable-курсора каждого варианта: "
                      "checkpoint <captured_at, event_key>. Курсор никогда не "
                      "опережает учтённые события.", y=y))
    y += 6
    panels.append(tbl(973, "Runtime runs (implementation revision)",
                      f"SELECT r.started_at AS \"Started at\", "
                      f"r.implementation_revision AS \"Implementation revision\", "
                      f"r.run_key AS \"Run key\" "
                      f"FROM {S}.runtime_run r ORDER BY r.started_at DESC "
                      f"LIMIT 20",
                      "История запусков рантайма: implementation revision и "
                      "момент выката исправления (FIX_DEPLOY_TS).", y=y))
    y += 6

    # ================= Post-Fix Accumulation (Issue #359) =================
    # FIX_DEPLOY_TS and the clean post-fix accumulation are displayed
    # SEPARATELY from the original activation date (panels 410/411).
    panels.append(row(956, "Post-Fix Accumulation", y)); y += 1
    fix_rev = "me-pqo-v1-source-capture-recovery-fix-v1"
    fix_ts_expr = (f"(SELECT min(started_at) FROM {S}.runtime_run r "
                   f"WHERE r.implementation_revision = '{fix_rev}')")
    panels.append(stat(975, "FIX_DEPLOY_TS",
                       f"SELECT to_char({fix_ts_expr} AT TIME ZONE 'UTC', "
                       f"'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"') AS value",
                       "Момент выката исправления Issue #359 — из "
                       "append-only runtime_run (первая строка с revision "
                       "me-pqo-v1-source-capture-recovery-fix-v1). Это не "
                       "дата активации (панель 410): freeze_ts сохранён, "
                       "чистое накопление считается от FIX_DEPLOY_TS.",
                       unit="string", decimals=None, w=8, y=y))
    panels.append(stat(976, "Days of clean post-fix accumulation",
                       f"SELECT round(extract(epoch FROM (now() - {fix_ts_expr}))"
                       f" / 86400.0, 2) AS value",
                       "Дробное число дней ЧИСТОГО post-fix накопления от "
                       "FIX_DEPLOY_TS (правило «минимум 30 дней» и чекпоинты "
                       "10/50/100/300 считаются отсюда). Отдельно от «Days "
                       "since activation» (панель 411). NULL до деплоя — N/A.",
                       unit="d", decimals=2, w=8, x=8, y=y))
    panels.append(stat(974, "Source capture coverage (post-fix)",
                       f"SELECT round((SELECT count(*) FROM {S}.source_event "
                       f"WHERE captured_at >= {fix_ts_expr})::numeric "
                       f"/ NULLIF((SELECT count(*) FROM "
                       f"dds.me_long_v2_inverse_short_oos2_v2_event "
                       f"WHERE capture_route='PRE_FILTER_SOURCE' "
                       f"AND signal_time > (SELECT freeze_ts FROM {S}.activation) "
                       f"AND captured_at >= {fix_ts_expr}), 0), 4) AS value",
                       "Полнота захвата ТОЛЬКО в чистом post-fix окне "
                       "(события, захваченные upstream после FIX_DEPLOY_TS). "
                       "Отдельно от lifetime-полноты (панель 963). NULL при "
                       "пустом окне (не 0).",
                       w=8, x=16, y=y))
    y += 4

    # ================= Market Feed Health (Issue #359) =====================
    # SEPARATE from Source Capture Health: captured signals never imply
    # trading readiness.  Source = per-cycle MARKET_FEED_HEALTH rows in
    # execution_observation (append-only) + EXIT_EVAL walk summaries.
    panels.append(row(957, "Market Feed Health", y)); y += 1
    fh = (f"FROM {S}.execution_observation o "
          f"WHERE o.source_coverage->>'kind' = 'MARKET_FEED_HEALTH'")
    fh_latest = (f"FROM (SELECT DISTINCT ON (symbol) * FROM "
                 f"{S}.execution_observation "
                 f"WHERE source_coverage->>'kind' = 'MARKET_FEED_HEALTH' "
                 f"ORDER BY symbol, captured_at DESC) o")
    panels.append(stat(980, "Market Feed Status",
                       "SELECT CASE "
                       "WHEN (SELECT count(*) " + fh +
                       " AND o.captured_at >= now() - interval '10 minutes') = 0 "
                       "THEN 'MARKET_FEED_OFFLINE' "
                       "WHEN (SELECT count(*) " + fh +
                       " AND o.captured_at >= now() - interval '10 minutes' "
                       "AND o.observed_market_price IS NULL) > 0 "
                       "THEN 'MARKET_FEED_DEGRADED' "
                       "ELSE 'MARKET_FEED_HEALTHY' END AS value",
                       "Статус ТОРГОВОГО контура (market feed) — отдельно от "
                       "Source Capture Health (строка 955). HEALTHY только "
                       "при свежих наблюдениях с ценами: захваченные сигналы "
                       "НЕ означают готовность торгового контура. До подключения "
                       "фика — MARKET_FEED_OFFLINE.",
                       unit="string", decimals=None, w=6, y=y))
    panels.append(stat(981, "Market Provider Type",
                       "SELECT (SELECT o.price_source " + fh +
                       " ORDER BY o.captured_at DESC LIMIT 1) AS value",
                       "Тип market provider: MDV1 (production Bybit adapter) / "
                       "JsonlMarketFeed / InMemoryMarketFeed. В production DB "
                       "режиме пустой InMemory запрещён (fail-closed "
                       "MARKET_FEED_NOT_CONFIGURED).",
                       unit="string", decimals=None, w=6, x=6, y=y))
    panels.append(stat(982, "Last successful market observation",
                       "SELECT to_char((SELECT max(o.received_at) " + fh +
                       ") AT TIME ZONE 'UTC', "
                       "'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"') AS value",
                       "Фактический момент ПОЛУЧЕНИЯ последнего рыночного "
                       "наблюдения (received_at — реальное время fetch, не "
                       "время решения). PIT-доказательство для п.5.",
                       unit="string", decimals=None, w=6, x=12, y=y))
    panels.append(stat(983, "Entry price coverage",
                       "SELECT round((SELECT count(*) " + fh +
                       " AND $__timeFilter(o.captured_at) "
                       "AND o.observed_market_price IS NOT NULL)::numeric "
                       "/ NULLIF((SELECT count(*) " + fh +
                       " AND $__timeFilter(o.captured_at)), 0), 4) AS value",
                       "Доля циклов, в которых feed отдал пригодную цену входа "
                       "(SOURCE_OK). NULL при пустом окне (не 0).",
                       w=6, x=18, y=y))
    panels.append(stat(984, "Complete VWAP120 windows",
                       "SELECT count(DISTINCT o.symbol) " + fh_latest +
                       " WHERE (o.source_coverage->'coverage'"
                       "->>'complete_windows')::int = 1",
                       "Число символов с ПОЛНЫМ окном VWAP120 (ровно 120 "
                       "закрытых 1-минутных свечей с фактическим turnover). "
                       "0 = окно неполное = вход невозможен.",
                       w=6, y=y + 4))
    panels.append(stat(985, "Turnover coverage",
                       "SELECT round(sum((o.source_coverage->'coverage'"
                       "->>'turnover_rows')::numeric) "
                       "/ NULLIF(sum((o.source_coverage->'coverage'"
                       "->>'rows')::numeric), 0), 4) " + fh_latest,
                       "Доля сохранённых свечей с фактическим turnover. "
                       "close×volume запрещён, отсутствующий turnover не "
                       "заполняется нулём — строка отклоняется. NULL при "
                       "пустом окне.",
                       w=6, x=6, y=y + 4))
    panels.append(stat(986, "Quote freshness",
                       "SELECT round(extract(epoch FROM (now() - "
                       "(SELECT max(o.received_at) " + fh + "))), 1) AS value",
                       "Возраст последней котировки в секундах. Котировки "
                       "старше max_quote_age отбрасываются как SOURCE_STALE "
                       "(никогда не подменяются).",
                       unit="s", decimals=1, w=6, x=12, y=y + 4))
    panels.append(stat(987, "PIT rejection count",
                       "SELECT COALESCE(sum((o.source_coverage->'counters'"
                       "->>'pit_rejections')::bigint), 0) " + fh +
                       " AND $__timeFilter(o.captured_at)",
                       "Сколько наблюдений было PIT-отвергнуто (данные, "
                       "полученные ПОСЛЕ запрошенного момента, не "
                       "используются ретроспективно).",
                       decimals=0, w=6, x=18, y=y + 4))
    panels.append(stat(988, "API errors (cumulative)",
                       "SELECT COALESCE(sum((o.source_coverage->'counters'"
                       "->>'api_errors')::bigint), 0) " + fh +
                       " AND $__timeFilter(o.captured_at)",
                       "КУМУЛЯТИВНЫЕ ошибки API Bybit на пути market feed "
                       "(fetch котировок / 1-мин свечей / funding). Диагностический "
                       "счётчик: НИКОГДА не сбрасывается и НИКОГДА не участвует в "
                       "автоматическом восстановлении статуса (DEGRADED->HEALTHY "
                       "определяется только текущим циклом, панель 1010).",
                       decimals=0, w=6, y=y + 8))
    panels.append(stat(989, "Funding availability",
                       "SELECT round((SELECT count(*) " + fh +
                       " AND $__timeFilter(o.captured_at) "
                       "AND o.funding_rate IS NOT NULL)::numeric "
                       "/ NULLIF((SELECT count(*) " + fh +
                       " AND $__timeFilter(o.captured_at)), 0), 4) AS value",
                       "Доля циклов с подтверждённой funding-ставкой "
                       "(period-aware, %). Отсутствующая ставка НИКОГДА не "
                       "заменяется 0.01 — фиксируется obligation.",
                       w=6, x=6, y=y + 8))
    panels.append(stat(990, "Exit evaluation coverage",
                       "SELECT round(sum((o.source_coverage"
                       "->>'bars_evaluated')::numeric) "
                       "/ NULLIF(sum((o.source_coverage->>'expected_bars')"
                       "::numeric), 0), 4) "
                       f"FROM {S}.execution_observation o "
                       "WHERE o.source_coverage->>'kind' = 'EXIT_EVAL' "
                       "AND $__timeFilter(o.captured_at)",
                       "Доля реально ПРОЙДЕННЫХ 1-мин свечей в exit-walk "
                       "(каждая закрытая свеча проходит STOP_FIRST лестницу; "
                       "пропущенные циклами свечи добираются). При отсутствии "
                       "данных exit evaluation НЕ считается выполненным.",
                       w=6, x=12, y=y + 8))
    panels.append(stat(991, "Source capture health vs market feed",
                       "SELECT (SELECT COALESCE(max(v), 'HEALTHY') FROM ( "
                       "SELECT CASE WHEN (SELECT count(*) FROM "
                       f"{S}.source_event s WHERE s.captured_at >= "
                       "now() - interval '10 minutes') = 0 "
                       "THEN 'SOURCE_CAPTURE_FAILED' ELSE NULL END AS v "
                       "UNION ALL SELECT CASE WHEN (SELECT count(*) " + fh +
                       " AND o.captured_at >= now() - interval '10 minutes' "
                       "AND o.observed_market_price IS NOT NULL) = 0 "
                       "THEN 'MARKET_FEED_OFFLINE' ELSE NULL END "
                       ") x) AS value",
                       "Сводка двух контуров РАЗДЕЛЬНО: источник сигналов и "
                       "рыночный фид — независимые зависимости. "
                       "SOURCE_CAPTURE_FAILED / MARKET_FEED_OFFLINE / HEALTHY.",
                       unit="string", decimals=None, w=6, x=18, y=y + 8))
    # ---- split health facts (Issue #359 exit-path integrity, п.6) --------
    # cumulative vs current-cycle errors are DIFFERENT facts; freshness is
    # per REQUIRED symbol (never min(quote_age)); unresolved data gaps and
    # successful-cycle streaks drive the automatic DEGRADED->HEALTHY recovery.
    panels.append(stat(1010, "API errors (current cycle)",
                       "SELECT COALESCE((SELECT (o.source_coverage"
                       "->>'current_cycle_errors')::int " + fh_latest + "), 0) "
                       "AS value",
                       "Ошибки API ИМЕННО в текущем цикле. Статус DEGRADED "
                       "автоматически снимается при нуле в новом успешном цикле, "
                       "даже если кумулятивный счётчик (988) ненулевой. "
                       "Скопировано из cumulative-счётчиков никогда не бывает.",
                       decimals=0, w=6, y=y + 12))
    panels.append(stat(1011, "Consecutive successful feed cycles",
                       "SELECT COALESCE((SELECT (o.source_coverage"
                       "->>'consecutive_successful_cycles')::int " + fh_latest +
                       "), 0) AS value",
                       "Сколько циклов подряд feed отработал без единой ошибки "
                       "и без непокрытых окон. Обнуляется только текущей ошибкой; "
                       "диагностические кумулятивные счётчики при этом не трогаются.",
                       decimals=0, w=6, x=6, y=y + 12))
    panels.append(stat(1012, "Unresolved exit data gaps",
                       "SELECT COALESCE((SELECT (o.source_coverage"
                       "->>'unresolved_exit_gaps')::int " + fh_latest + "), 0) "
                       "AS value",
                       "Число позиций с НЕвосстановленным разрывом обязательных "
                       "свечей в exit-walk (п.4.10: NONE/TEMPORARY/RECOVERED/"
                       "UNRESOLVED). Пока разрыв не закрыт, ни SL/TP, ни TIMEOUT "
                       "не формируются (никакой fallback-оценки).",
                       decimals=0, w=6, x=12, y=y + 12))
    panels.append(stat(1013, "Stale required symbols",
                       "SELECT COALESCE((SELECT count(*) FROM jsonb_each("
                       "o.source_coverage->'required_symbol_freshness') e "
                       "WHERE (e.value->>'fresh')::bool = FALSE) " + fh_latest +
                       "), 0) AS value",
                       "Число ОБЯЗАТЕЛЬНЫХ символов с устаревшей котировкой. "
                       "Свежесть проверяется по каждому символу отдельно: "
                       "min(quote_age) запрещён — одна свежая котировка никогда "
                       "не маскирует устаревшие (п.6).",
                       decimals=0, w=6, x=18, y=y + 12))
    panels.append(stat(1014, "Required-symbol freshness (detail)",
                       "SELECT (SELECT COALESCE(o.source_coverage"
                       "->'required_symbol_freshness', '{}'::jsonb)::text " +
                       fh_latest + ") AS value",
                       "Текущая свежесть котировок по каждому обязательному "
                       "символу (age_s / fresh). Карта состояния для диагностики "
                       "старения конкретного символа.",
                       unit="string", decimals=None, w=12, y=y + 16))
    panels.append(stat(1015, "Last successful feed cycle",
                       "SELECT to_char((SELECT (o.source_coverage"
                       "->>'last_successful_cycle_at')::timestamptz " +
                       fh_latest + ") AT TIME ZONE 'UTC', "
                       "'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"') AS value",
                       "Момент последнего полностью успешного цикла market feed "
                       "(0 ошибок и 0 непокрытых окон) — восстанавливается "
                       "автоматически при возврате к HEALTHY.",
                       unit="string", decimals=None, w=6, x=12, y=y + 16))
    panels.append(stat(1016, "Unresolved window gaps (feed)",
                       "SELECT COALESCE((SELECT count(*) FROM jsonb_each("
                       "o.source_coverage->'unresolved_gaps') g "
                       "WHERE (g.value->>'unresolved')::bool = TRUE) " +
                       fh_latest + "), 0) AS value",
                       "Число символов с невосстановленными пропусками свечей в "
                       "рабочем окне market feed (window-разрывы, не exit-walk). "
                       "Любой ненулевой разрыв держит статус DEGRADED до "
                       "восстановления данных через rate-limited API.",
                       decimals=0, w=6, x=18, y=y + 16))
    y += 20

    # ---- Market Feed Fix & Trading Accumulation (Issue #359) ----
    panels.append(row(958, "Market Feed Fix & Trading Accumulation", y)); y += 1
    mf_rev = "me-pqo-v1-market-feed-integration-v1"
    mf_fix_ts = (f"(SELECT min(started_at) FROM {S}.runtime_run r "
                 f"WHERE r.implementation_revision = '{mf_rev}')")
    panels.append(stat(993, "MARKET_FEED_FIX_TS",
                       f"SELECT to_char({mf_fix_ts} AT TIME ZONE 'UTC', "
                       f"'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"') AS value",
                       "Момент подключения production market feed — первая "
                       "строка runtime_run с revision "
                       "me-pqo-v1-market-feed-integration-v1. Отдельно и от "
                       "даты активации (410), и от FIX_DEPLOY_TS (975). NULL "
                       "до деплоя фида — N/A.",
                       unit="string", decimals=None, w=8, y=y))
    panels.append(stat(994, "Clean Trading Accumulation Days",
                       f"SELECT round(extract(epoch FROM (now() - {mf_fix_ts}))"
                       f" / 86400.0, 2) AS value",
                       "Дробное число дней накопления с подключённым market "
                       "feed (от MARKET_FEED_FIX_TS). Отдельно от «Days of "
                       "clean post-fix accumulation» (976) — у захвата и у "
                       "торгового контура РАЗНЫЕ часы. NULL до деплоя — N/A.",
                       unit="d", decimals=2, w=8, x=8, y=y))
    panels.append(stat(995, "Trading readiness (source capture is NOT readiness)",
                       "SELECT CASE "
                       f"WHEN {mf_fix_ts} IS NULL "
                       "THEN 'MARKET_FEED_NOT_DEPLOYED' "
                       "WHEN (SELECT count(*) " + fh +
                       " AND o.captured_at >= now() - interval '10 minutes' "
                       "AND o.observed_market_price IS NOT NULL) = 0 "
                       "THEN 'SOURCE_CAPTURE_ONLY_NOT_TRADING_READY' "
                       "WHEN (SELECT count(*) " + fh_latest +
                       " WHERE (o.source_coverage->'coverage'"
                       "->>'complete_windows')::int = 1) = 0 "
                       "THEN 'WAITING_FOR_COMPLETE_VWAP120' "
                       "ELSE 'TRADING_CONTOUR_READY' END AS value",
                       "Готовность ТОРГОВОГО контура. Наличие захваченных "
                       "сигналов НЕ означает готовность: нужны live-цены, "
                       "полное окно VWAP120 с turnover и подтверждённый "
                       "funding. Иначе — явный статус ожидания.",
                       unit="string", decimals=None, w=8, x=16, y=y))
    y += 4
    def qvar(name: str, sql: str, multi: bool = True, include_all: bool = True) -> dict:
        return {"name": name, "type": "query", "datasource": DATASOURCE,
                "query": sql, "multi": multi, "includeAll": include_all,
                "refresh": 1, "sort": 1, "label": name}

    templating = {"list": [
        qvar("Variant", f"SELECT DISTINCT variant_id AS __text, variant_id AS __value "
                        f"FROM {S}.position_ledger ORDER BY 1"),
        qvar("Symbol", f"SELECT DISTINCT symbol AS __text, symbol AS __value "
                       f"FROM {S}.source_event ORDER BY 1"),
        qvar("Market Regime", f"SELECT DISTINCT market_regime AS __text, market_regime AS __value "
                              f"FROM {S}.diagnostic_feature WHERE market_regime IS NOT NULL ORDER BY 1"),
        qvar("Asset Class", f"SELECT DISTINCT asset_class AS __text, asset_class AS __value "
                            f"FROM {S}.diagnostic_feature WHERE asset_class IS NOT NULL ORDER BY 1"),
        qvar("Trading Session", f"SELECT DISTINCT trading_session AS __text, trading_session AS __value "
                                f"FROM {S}.diagnostic_feature WHERE trading_session IS NOT NULL ORDER BY 1"),
        {"name": "Position Status", "type": "custom", "query": "OPEN,CLOSED",
         "multi": True, "includeAll": True, "label": "Position Status"},
        {"name": "Exit Reason", "type": "custom",
         "query": "TP1,TP2,TP3,STOP_LOSS,TIMEOUT,DEADLINE",
         "multi": True, "includeAll": True, "label": "Exit Reason"},
    ]}

    return {
        "uid": UID,
        "title": TITLE,
        "description": ("ME_INVERSE_SHORT_ENTRY_QUALITY_PROSPECTIVE_OOS_V1 — isolated "
                        "paper-only / prospective-only research contour. Freeze timestamp "
                        f"{FREEZE_TS}. No data before the freeze is shown. Missing metrics "
                        "render as N/A, never 0. Reaching a checkpoint is not evidence of a "
                        "trading edge."),
        "tags": ["trad_bot", "research", "oos", "me_inverse_short", "entry_quality"],
        "timezone": "utc",
        "schemaVersion": 39,
        "version": 1,
        "editable": True,
        "graphTooltip": 1,
        "refresh": "1m",
        "time": {"from": FREEZE_TS, "to": "now"},
        "timepicker": {"refresh_intervals": ["1m", "5m", "15m", "1h", "6h", "1d"]},
        "templating": templating,
        "annotations": {"list": []},
        "panels": panels,
        "links": [],
    }


def main() -> int:
    out = os.path.join(os.path.dirname(__file__), "..", "..",
                       "monitoring", "grafana", "dashboards",
                       "me-inverse-short-entry-quality-oos-v1.json")
    out = os.path.abspath(out)
    data = build()
    text = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=False) + "\n"
    with open(out, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    print("wrote", out)
    print("panels:", sum(1 for p in data["panels"] if p.get("type") != "row"))
    print("rows:", sum(1 for p in data["panels"] if p.get("type") == "row"))
    print("datasource uid:", DATASOURCE_UID)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
