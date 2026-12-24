# 10 — Monitoring SQL

**Эксперимент:** `ME_INVERSE_SHORT_ENTRY_QUALITY_PROSPECTIVE_OOS_V1`
**Схема:** `research_me_entry_quality_prospective_oos`
**База:** `trad_bot` @ trad-bot-01
**Режим:** все запросы **READ ONLY** (`SELECT` / `EXPLAIN`), ни один не пишет в БД

> Использовать роль **только для чтения**. Ни один запрос ниже не содержит
> `INSERT`/`UPDATE`/`DELETE`/`DDL`. Секреты и значения переменных окружения
> здесь не приводятся.

---

## 0. Шаблон подключения

```
psql -h 127.0.0.1 -U <readonly_role> -d trad_bot -X -A -t -F' | ' -f <queries.sql>
```

---

## 1. Runtime health

```sql
-- 1.1 Общее состояние контура
SELECT 'activation_status'   AS metric, status        AS value
  FROM research_me_entry_quality_prospective_oos.activation
UNION ALL
SELECT 'freeze_ts',      freeze_ts::text
  FROM research_me_entry_quality_prospective_oos.activation
UNION ALL
SELECT 'protocol_fingerprint', protocol_fingerprint
  FROM research_me_entry_quality_prospective_oos.activation;

-- 1.2 Последняя активность
SELECT now() - max(decision_at) AS since_last_decision
  FROM research_me_entry_quality_prospective_oos.admission_decision;

-- 1.3 Задержка источника (самое свежее принятое событие против now())
SELECT now() - max(signal_time) AS source_lag
  FROM research_me_entry_quality_prospective_oos.source_event;
```

## 2. Activation state

```sql
SELECT experiment_id, status, freeze_ts, protocol_version,
       protocol_fingerprint, created_at, updated_at
  FROM research_me_entry_quality_prospective_oos.activation;
```

Ожидание до отдельного разрешения на активацию: **`status = 'DISABLED'`**.

## 3. Захваченные source-события

```sql
-- 3.1 Всего и по дням
SELECT count(*) AS total, count(DISTINCT source_event_key) AS distinct_keys,
       sum(redelivery_count) AS redeliveries
  FROM research_me_entry_quality_prospective_oos.source_event;

SELECT date_trunc('day', signal_time)::date AS day, count(*)
  FROM research_me_entry_quality_prospective_oos.source_event
 GROUP BY 1 ORDER BY 1 DESC LIMIT 30;
```

## 4. Полнота доставки источника

```sql
-- 4.1 Сверка с upstream (dds) по окну: сколько upstream-событий не дошло до нас
SELECT count(*) AS upstream_rows
  FROM dds.me_long_v2_inverse_short_oos2_v2_event u
 WHERE u.capture_route = 'PRE_FILTER_SOURCE'
   AND u.signal_time >= (SELECT min(signal_time)
                           FROM research_me_entry_quality_prospective_oos.source_event);

-- 4.2 Пропуски: upstream есть, у нас нет
SELECT u.event_key, u.symbol, u.signal_time
  FROM dds.me_long_v2_inverse_short_oos2_v2_event u
 WHERE u.capture_route = 'PRE_FILTER_SOURCE'
   AND NOT EXISTS (SELECT 1
                     FROM research_me_entry_quality_prospective_oos.source_event s
                    WHERE s.source_identity = u.event_key)
 ORDER BY u.signal_time DESC
 LIMIT 50;

-- 4.3 «Сироты»: у нас есть, upstream не знает (не должно быть > 0)
SELECT s.source_event_key, s.symbol, s.signal_time
  FROM research_me_entry_quality_prospective_oos.source_event s
 WHERE NOT EXISTS (SELECT 1
                     FROM dds.me_long_v2_inverse_short_oos2_v2_event u
                    WHERE u.event_key = s.source_identity)
 ORDER BY s.signal_time DESC
 LIMIT 50;
```

> `source_identity` хранит исходный `event_key` upstream-потока, поэтому связка
> прослеживается от исследовательского события к продакшн-потоку.

## 5. Допуск: принятые / отклонённые по вариантам

```sql
-- 5.1 Последнее решение на событие (учитывает повторные попытки)
WITH last AS (
  SELECT DISTINCT ON (source_event_key, variant_id)
         source_event_key, variant_id, status, status_reason, decided_at
    FROM research_me_entry_quality_prospective_oos.admission_decision
   ORDER BY source_event_key, variant_id, attempt_no DESC
)
SELECT variant_id, status, status_reason, count(*)
  FROM last
 GROUP BY 1, 2, 3
 ORDER BY 1, 4 DESC;

-- 5.2 Сводка статусов
WITH last AS (
  SELECT DISTINCT ON (source_event_key, variant_id)
         variant_id, status
    FROM research_me_entry_quality_prospective_oos.admission_decision
   ORDER BY source_event_key, variant_id, attempt_no DESC
)
SELECT variant_id,
       count(*) FILTER (WHERE status = 'ENTERED')                    AS entered,
       count(*) FILTER (WHERE status = 'FILTER_REJECTED')            AS filter_rejected,
       count(*) FILTER (WHERE status = 'CAPACITY_PENDING')            AS capacity_deferred,
       count(*) FILTER (WHERE status = 'SYMBOL_REJECTED')             AS symbol_rejected,
       count(*) FILTER (WHERE status = 'EXPIRED')                     AS ttl_expired,
       count(*) FILTER (WHERE status = 'SOURCE_BLOCKED')              AS source_blocked,
       count(*) FILTER (WHERE status = 'SOURCE_BLOCKED_AT_TTL')       AS source_blocked_at_ttl
  FROM last
 GROUP BY 1 ORDER BY 1;
```

## 6. Позиции и ёмкость

```sql
-- 6.1 Открытые / закрытые по вариантам
SELECT variant_id, status, count(*)
  FROM research_me_entry_quality_prospective_oos.position_ledger
 GROUP BY 1, 2 ORDER BY 1, 2;

-- 6.2 Утилизация ёмкости (лимит 12 на вариант)
SELECT variant_id, count(*) AS open_positions,
       round(count(*)::numeric / 12 * 100, 1) AS capacity_util_pct
  FROM research_me_entry_quality_prospective_oos.position_ledger
 WHERE status = 'OPEN'
 GROUP BY 1 ORDER BY 1;

-- 6.3 Очередь ожидания
SELECT variant_id, count(*) AS pending
  FROM research_me_entry_quality_prospective_oos.event_state
 WHERE state = 'PENDING'
 GROUP BY 1 ORDER BY 1;

-- 6.4 Одновременно открытые позиции (зависимость перекрытий)
SELECT max(concurrent) AS max_concurrent_open
  FROM (SELECT count(*) OVER (ORDER BY entered_at) AS concurrent
          FROM research_me_entry_quality_prospective_oos.position_ledger) t;
```

## 7. Обязательства по фандингу

```sql
SELECT variant_id,
       count(*) FILTER (WHERE funding_periods_charged > 0) AS positions_with_funding,
       sum(funding_paid)                                    AS funding_paid_signed
  FROM research_me_entry_quality_prospective_oos.position_ledger
 GROUP BY 1 ORDER BY 1;

-- Помнить: funding_paid ЗНАКОВЫЙ (миграция 099). Отрицательное значение
-- означает, что позиция ПОЛУЧИЛА фандинг (типично для SHORT).
```

## 8. Reconciliation errors

```sql
-- 8.1 Баланс: INITIAL_BALANCE + sum(net_pnl) - funding == текущий баланс
SELECT p.variant_id,
       b.balance AS stored_balance,
       10000.0 + COALESCE(SUM(p.net_pnl), 0) - COALESCE(SUM(p.funding_paid), 0)
                 AS reconstructed_balance,
       b.balance - (10000.0 + COALESCE(SUM(p.net_pnl), 0)
                          - COALESCE(SUM(p.funding_paid), 0)) AS drift
  FROM research_me_entry_quality_prospective_oos.position_ledger p
  JOIN research_me_entry_quality_prospective_oos.virtual_balance b
    ON b.variant_id = p.variant_id
 WHERE p.status = 'CLOSED'
 GROUP BY 1, 2
 ORDER BY 1;

-- 8.2 exactly-once: одно source-событие -> не более одной позиции
SELECT source_event_key, count(*) AS n
  FROM research_me_entry_quality_prospective_oos.position_ledger
 GROUP BY 1 HAVING count(*) > 1;

-- 8.3 Ноги закрытия должны сходиться с размером позиции
SELECT p.position_key, p.position_size,
       COALESCE(SUM(l.quantity), 0) AS legs_total,
       p.position_size - COALESCE(SUM(l.quantity), 0) AS diff
  FROM research_me_entry_quality_prospective_oos.position_ledger p
  LEFT JOIN research_me_entry_quality_prospective_oos.close_leg_ledger l
    ON l.position_key = p.position_key
 WHERE p.status = 'CLOSED'
 GROUP BY 1, 2
HAVING ABS(p.position_size - COALESCE(SUM(l.quantity), 0)) > 1e-9;

-- 8.4 Кулдаун: входы одного символа ближе 12 ч
SELECT a.symbol, a.entered_at AS first_entry, b.entered_at AS second_entry
  FROM research_me_entry_quality_prospective_oos.position_ledger a
  JOIN research_me_entry_quality_prospective_oos.position_ledger b
    ON b.symbol = a.symbol AND b.entered_at > a.entered_at
 WHERE b.entered_at - a.entered_at < interval '12 hours'
   AND a.variant_id = b.variant_id
 ORDER BY 1, 2;

-- 8.5 Ёмкость: больше 12 открытых одновременно
SELECT variant_id, count(*)
  FROM research_me_entry_quality_prospective_oos.position_ledger
 WHERE status = 'OPEN'
 GROUP BY 1 HAVING count(*) > 12;

-- 8.6 Двойное списание расходов после restart (одинаковый source_event_key,
--     повторные entry_fee)
SELECT position_key, count(DISTINCT entry_fee) AS distinct_fees
  FROM research_me_entry_quality_prospective_oos.position_ledger
 GROUP BY 1 HAVING count(DISTINCT entry_fee) > 1;
```

**Ожидание:** все запросы 8.1–8.6 возвращают **ноль строк** / нулевой `drift`.

## 9. Покрытие захвата наблюдений

```sql
SELECT count(*)                                          AS observations,
       count(DISTINCT source_event_key)                  AS with_source_event,
       count(*) FILTER (WHERE position_key IS NOT NULL)  AS with_position,
       min(observed_at), max(observed_at),
       count(*) FILTER (WHERE source_coverage->>'kind' = 'PERIODIC_10S') AS periodic_10s
  FROM research_me_entry_quality_prospective_oos.execution_observation;

-- Покрытие решений наблюдениями: каждое решение должно иметь наблюдение
SELECT d.variant_id, count(DISTINCT d.source_event_key) AS decisions,
       count(DISTINCT o.source_event_key)               AS with_observation
  FROM research_me_entry_quality_prospective_oos.admission_decision d
  LEFT JOIN research_me_entry_quality_prospective_oos.execution_observation o
    ON o.source_event_key = d.source_event_key
 GROUP BY 1 ORDER BY 1;
```

## 10. Ретеншн и место на диске

```sql
-- 10.1 Объём по таблицам
SELECT relname AS table_name,
       pg_size_pretty(pg_total_relation_size(c.oid)) AS total_size
  FROM pg_class c
  JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = 'research_me_entry_quality_prospective_oos'
   AND c.relkind = 'r'
 ORDER BY pg_total_relation_size(c.oid) DESC;

-- 10.2 Строки наблюдений старше 90 дней (кандидаты на ретеншн-очистку)
-- G05 (Round 3): канонический предикат — по captured_at (время доступа,
-- НЕ observed_at), с исключением funding-истории и неизвестного kind:
-- триггер защитит и строку с funding_amount, и строку с kind IS NULL,
-- но задание должно использовать корректный предикат с первого запуска.
SELECT count(*) AS rows_past_retention
  FROM research_me_entry_quality_prospective_oos.execution_observation
 WHERE captured_at < NOW() - INTERVAL '90 days'
   AND source_coverage->>'kind' <> 'FUNDING_SETTLEMENT'
   AND NOT (ohlcv ? 'funding_amount');

-- 10.3 Общий размер схемы
SELECT pg_size_pretty(SUM(pg_total_relation_size(c.oid)))
  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = 'research_me_entry_quality_prospective_oos';
```

Порог тревоги: приближение к `OBSERVATION_MAX_BYTES` ≈ **1.1 ГБ**.

## 11. Метрики §12 (Net E[R], Net PnL, PF, Max DD)

```sql
-- 11.1 Основные метрики по закрытым позициям
SELECT variant_id,
       count(*)                                            AS closed,
       round(AVG(net_pnl / NULLIF(risk_usdt, 0)), 4)       AS net_expectancy_r,
       round(SUM(net_pnl), 2)                              AS net_pnl,
       round(SUM(net_pnl) FILTER (WHERE net_pnl > 0)
             / NULLIF(ABS(SUM(net_pnl) FILTER (WHERE net_pnl < 0)), 0), 3) AS profit_factor,
       round(100.0 * count(*) FILTER (WHERE net_pnl > 0) / count(*), 1)    AS win_rate_pct
  FROM research_me_entry_quality_prospective_oos.position_ledger
 WHERE status = 'CLOSED'
 GROUP BY 1 ORDER BY 1;
```

> **`win_rate_pct` — справочная метрика.** Выбор варианта никогда не делается
> по одному только Win Rate (§12). Max Drawdown считается по кривой капитала
> отдельно (в `metrics.py`), SQL здесь даёт только сводку.

## 12. Попарные исходы по общим source-событиям

```sql
WITH closed AS (
  SELECT variant_id, source_event_key, net_pnl
    FROM research_me_entry_quality_prospective_oos.position_ledger
   WHERE status = 'CLOSED'
)
SELECT l.variant_id AS left_v, r.variant_id AS right_v,
       count(*)                                            AS paired_events,
       round(SUM(l.net_pnl), 2)                            AS left_sum,
       round(SUM(r.net_pnl), 2)                            AS right_sum,
       count(*) FILTER (WHERE r.net_pnl > l.net_pnl)       AS right_better
  FROM closed l
  JOIN closed r ON r.source_event_key = l.source_event_key
 WHERE l.variant_id < r.variant_id
 GROUP BY 1, 2 ORDER BY 1, 2;
```

## 13. Контрольные точки

```sql
-- 13.1 Закрытых позиций Control (A) — пороги 10 / 50 / 100 / 300
SELECT count(*) AS closed_control_positions
  FROM research_me_entry_quality_prospective_oos.position_ledger
 WHERE variant_id = 'A' AND status = 'CLOSED';

-- 13.2 Завершённые исходы J и его покрытие source-событий
SELECT (SELECT count(*) FROM research_me_entry_quality_prospective_oos.position_ledger
         WHERE variant_id = 'J' AND status = 'CLOSED') AS j_completed_outcomes,
       (SELECT count(DISTINCT source_event_key)
          FROM research_me_entry_quality_prospective_oos.admission_decision
         WHERE variant_id = 'J')                        AS j_source_events_decided;

-- 13.3 Исходы не завершены (открытые позиции с неоплаченным фандингом и т.п.)
SELECT variant_id, count(*)
  FROM research_me_entry_quality_prospective_oos.position_ledger
 WHERE status = 'OPEN' AND closed_at IS NULL
 GROUP BY 1;
```

Пороги для J: `MIN_J_COMPLETED_OUTCOMES = 100`, `MIN_J_SOURCE_COVERAGE = 0.80`.
Полные правила — `reports/me_inverse_short_entry_quality_prospective_oos_v1/09_evaluation_criteria.md`.

## 14. Проверка «продакшн не тронут»

```sql
-- Ни одна запись dds.* не должна ссылаться на нашу схему.
SELECT count(*) AS suspicious_grants
  FROM information_schema.role_table_grants
 WHERE grantee IN (SELECT rolname FROM pg_roles WHERE rolname LIKE '%pqo%')
   AND table_schema = 'dds';
```

Ожидание: **0**.

---

## 15. Сводка частоты опроса

| Группа запросов | Частота |
|---|---|
| §1 health, §2 activation | каждые 5 мин |
| §3–§5 источник и допуск | каждый час |
| §6–§8 позиции, фандинг, reconciliation | раз в день |
| §9–§10 наблюдения и диск | раз в день |
| §11–§13 метрики и контрольные точки | раз в день |
| §14 «продакшн не тронут» | после каждого развёртывания |
