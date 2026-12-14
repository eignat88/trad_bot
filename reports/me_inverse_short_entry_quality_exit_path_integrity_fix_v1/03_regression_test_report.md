# 03 — Regression Test Report

**Дата:** 2026-12-14 (обновлён в ходе финального crash-consistency ревью).
**Исполнитель:** кодовая база `trad_bot_inverse_clean`, venv Python 3.13.17
(`.venv\Scripts\python.exe`).

## 1. Итог

```
235 passed, 0 skipped   (полный регресс, ~60 с)
```

Состав (точные количества по `pytest --collect-only`):

| Модуль тестов | Тестов | Статус |
|---|---|---|
| `test_me_entry_quality_prospective_oos_v1_persistence.py` | 18 | ✅ (вкл. scratch-PostgreSQL) |
| `test_me_entry_quality_prospective_oos_v1_portfolio_and_controls.py` | 23 | ✅ |
| `test_me_entry_quality_prospective_oos_v1_reconciliation.py` | 19 | ✅ (вкл. scratch-PG) |
| `test_me_entry_quality_prospective_oos_v1_runtime_service.py` | 15 | ✅ |
| `test_me_entry_quality_prospective_oos_v1_source_and_features.py` | 20 | ✅ |
| `test_me_entry_quality_prospective_oos_v1_source_integration.py` | 20 | ✅ |
| `test_me_inverse_short_entry_quality_oos_v1_grafana_contract.py` | 36 | ✅ (+3 новых) |
| `test_me_entry_quality_source_capture_recovery_v1.py` | 33 | ✅ |
| `test_me_pqo_market_feed_integration_v1.py` | 24 | ✅ |
| `test_me_pqo_exit_path_integrity_v1.py` | **27** | ✅ (17 + 5 pre-deploy + 5 final) |

DB-тесты выполнялись на throwaway-кластере `var\_pqo_pgcheck` (PostgreSQL
17.2, порт 5455) с миграциями 098+099+100+**101**; курсор exit-walk проверен и
против реального PostgreSQL (round-trip + grid-constraint).

Дополнительно: существующие фикстуры расширены только горизонтом синтетических
свечей (`flat_candles`: 2400 → 7500 строк) — без изменения ожиданий: обход
теперь (корректно) требует все допустимые свечи до deadline перед TIMEOUT.

## 2. Матрица 17 обязательных сценариев (п.9)

| # | Сценарий | Тест | Ключевая проверка |
|---|---|---|---|
| 1 | Одна отсутствующая свеча внутри диапазона | `test_one_missing_candle_inside_the_range_stops_the_cursor` | курсор = `open_ms` дыры (не 4..6); `bars_evaluated=2`; `EXIT_EVAL_INCOMPLETE` |
| 2 | Отсутствует последняя закрытая свеча | `test_missing_last_closed_candle_defers_the_live_check` | живая проверка не выполняется; `EXIT_EVAL` не публикуется |
| 3 | Восстановление пропуска в следующем цикле | `test_gap_is_recovered_in_the_next_cycle` | повтор через общий API стартует с отсутствующей свечи; `temporary=1, recovered=1`; `gap_state=RECOVERED` |
| 4 | Несколько пропущенных минут | `test_several_missing_minutes_form_one_gap_record` | ОДИН gap с началом на первой пропущенной; счётчик `temporary=1` |
| 5 | Разрыв > 240 минут | `test_gap_wider_than_one_request_is_fetched_from_its_start` | чанки ≤ 240 мин; старт каждого запроса = текущая отсутствующая свеча; 500 баров ровно по одному |
| 6 | Данные до смены минуты, решение после | `test_data_received_before_the_minute_change_serves_the_next_decision` | полученная свеча использована; свеча, полученная после инстанта решения, не используется ретроактивно |
| 7 | Вход внутри минутной свечи | `test_entry_inside_a_minute_candle_excludes_the_straddling_candle` | свеча, накрывающая вход, с SL-всплеском НЕ срабатывает (`bars_evaluated=1`) |
| 8 | Restart с открытой позицией | `test_restart_with_open_position_resumes_the_durable_cursor` | RECONSTRUCTED → WALK; 2+3 бара = 5, повторов нет |
| 9 | Restart после частичного TP | `test_restart_after_partial_tp_never_duplicates_the_leg` | TP1 не берётся дважды (stage-guard + дедуп лега) |
| 10 | SL в ранее пропущенной свече | `test_sl_in_an_earlier_skipped_candle_fires_on_recovery` | после восстановления — SL по LEVEL (замороженная заливка) |
| 11 | SL/TP до наступления TIMEOUT | `test_sl_before_the_deadline_beats_the_timeout` | все допустимые свечи ≤ deadline обойдены ДО TIMEOUT; `TIMEOUT_CLOSE` не публикуется |
| 12 | Недостаточное покрытие на deadline | `test_insufficient_coverage_at_the_deadline_never_fabricates_timeout` | позиция остаётся OPEN; никакого выдуманного TIMEOUT; `data_gap=true` |
| 13 | Досрочное завершение обхода | `test_bars_evaluated_counts_only_actually_processed_bars` | `bars_evaluated=3` при диапазоне 5 |
| 14 | API-ошибка → восстановление → HEALTHY | `test_api_failure_then_recovery_restores_health_automatically` | DEGRADED→HEALTHY автоматически; `counters.api_errors=1` сохраняется |
| 15 | Один свежий символ при устаревших | `test_one_fresh_required_symbol_never_hides_stale_ones` | `fresh` по каждому символу; DEGRADED (не HEALTHY через `min(quote_age)`) |
| 16 | Отклонение общим limiter → восстановление | `test_shared_limiter_rejection_recovers_and_keeps_the_gap_visible` | ошибка видима (`api_errors`), статус лечится сам; повтор диапазона успешен |
| 17 | Сохранение протокольного фингерпринта | `test_protocol_fingerprint_is_preserved` | `9c918fd8…25357` без изменений; health отдаёт тот же фингерпринт |

## 2b. Ревью-сценарии (10 доп. тестов)

**Pre-deploy review (5):**

| Сценарий | Тест |
|---|---|
| Crash между записью ноги и сохранением курсора → без двойного букинга | `test_crash_after_leg_before_cursor_replays_without_double_booking` |
| Нога+позиция+virtual balance — одна транзакция (all-or-nothing) | `test_leg_position_and_balance_write_one_atomic_transaction` |
| Повтор свечи: STOP_FIRST и одно исполнение на стадию | `test_replayed_candle_keeps_stop_first_and_one_execution_per_stage` |
| Пост-deadline котировка никогда не подменяет цену | `test_timeout_after_lag_never_fills_at_a_post_deadline_quote` |
| Источники цены TIMEOUT явны и ограничены | `test_timeout_price_sources_are_explicit_and_bounded` |

**Final crash-consistency review (5):**

| Сценарий | Тест |
|---|---|
| Crash после коммита TP1 и до сохранения курсора ≡ непрерывный прогон | `test_crash_after_leg_commit_before_cursor_is_identical_to_no_crash` |
| Crash после сохранения курсора и до live check ≡ непрерывный прогон | `test_crash_after_cursor_save_before_live_check_is_identical_to_no_crash` |
| Результат не зависит от числа циклов и рестартов | `test_outcome_is_independent_of_cycle_count_and_restarts` |
| Ошибка записи курсора — громкая, повтор безопасен | `test_cursor_write_failure_fails_the_cycle_loudly_and_replays_safely` |
| RECONSTRUCTED не применяет свечи до partial close к более позднему состоянию | `test_reconstructed_replay_never_applies_pre_close_candles` |

Эквивалентность проверяется полным «отпечатком» результата: количество и
последовательность close legs (`leg_seq`/`exit_reason`), `quantity`,
`fill_price`, `reference_price`, `gross_pnl`, `exit_fee`, `exit_slippage`,
`entry_cost_share`, `net_pnl`, `remaining_size`, `position_size`, virtual
balance, `funding_paid`/`funding_periods_charged`, durable cursor
(`next_open_ms`/`bars_evaluated_total`/`gap_state`). Сравнивается всё, кроме
`executed_at` (момент решения — это метка времени, а не результат).

## 3. Сквозные инварианты (закреплены тестами)

* PIT: свеча/котировка отдаётся только при `received_at ≤ at_ms` и
  `observed_at ≤ at_ms` (сценарии 6 + фазовые тесты 24 market-feed).
* Идемпотентность рестарта: повтор RECONSTRUCTED не создаёт дублей ног и
  не перезаряжает funding (`funding_periods_charged`).
* Crash/no-crash эквивалентность: восстановление после падения между
  коммитом ноги и сохранением курсора (и после сохранения курсора до live
  check) даёт бит-в-бит тот же финансовый результат, что и непрерывный
  прогон; результат не зависит от числа циклов и рестартов.
* Обязательное состояние громкое: ошибка записи `exit_eval_cursor`
  завершает цикл исключением (не «успешной обработкой»).
* Ошибки ленты: кумулятивные счётчики только растут; статус — производная
  текущего цикла.
* Границы свечей: недопустимы свечи, накрывающие вход или deadline.
* События сохраняют имена контракта: `EXIT_EVAL`, `EXIT_EVAL_INCOMPLETE`,
  `DEFERRED_NO_QUOTE`, `EXIT_EVAL_DEFERRED`, `TIMEOUT_CLOSE`,
  `FUNDING_SETTLED` (никаких переименований).

## 4. Известные ограничения тестовой базы

* `tests/test_me_pqo_exit_path_integrity_v1.py` использует scriptable-фид
  (`ScriptedFeed`) для точного контроля дыр/ретраев; интеграция с реальным
  Bybit-адаптером покрыта `test_me_pqo_market_feed_integration_v1.py` +
  live smoke фазы 3 (без позиций).
* Реальный 7200-минутный горизонт проверен синтетически (сценарии 11/12);
  живой прогон TIMEOUT будет наблюдаться только на накоплении (отчёт 07).
* Quote-зависимые стадии (расширение диапазона свечи живой котировкой)
  остаются функцией момента решения — как и в замороженном рабочем контуре;
  цена заливки при этом всегда LEVEL. Эквивалентность тестов гарантируется
  при одинаковой котировке (это свойство протокола, не дефект крэш-восстановления).
