# 07 — Execution & Exit Acceptance (Phase 07.4)

**Gate:** `EXECUTION_AND_EXIT_INTEGRITY_PASS` · **Дата:** 2026-07-08

**Батарея:** `tests/test_me_inverse_short_non_crypto_phase07_execution_boundary_v1.py`
**Результат: 20 passed / 0 skipped** (pure, без PostgreSQL).

```
python -m pytest tests/test_me_inverse_short_non_crypto_phase07_execution_boundary_v1.py -q
=> 20 passed in 0.24s
```

---

## 1. Граница gap 1799 / 1800 / 1801 (строгий `>`)

| Длительность gap | Ожидание по контракту | Факт |
|---|---|---|
| 1799 s | TEMPORARY | ✅ TEMPORARY |
| **1800 s** | **TEMPORARY** (промоушен строго `>`) | ✅ TEMPORARY |
| 1801 s | UNRESOLVED | ✅ UNRESOLVED |

Проверено на обоих путях — `monitor()` и `attempt_recovery()` — против
`GAP_TEMPORARY_THRESHOLD_S == 1800 == 30*60`; формулировка контракта
«promotion strictly >» заассерчена буквально.

## 2. Исполнение и свечные сценарии

| Сценарий | Подтверждение |
|---|---|
| Entry timing | ready_minute = ceil+1 границы; свеча минуты решения; TTL `>= expires` |
| SL_FIRST | при SL и TP в одной свече — сначала SL |
| Полный TP | fill = target точно; gap-улучшения нет; `TAKE_PROFIT_GAP` не существует |
| STOP_LOSS_GAP | `open > stop` → fill по open, причина STOP_LOSS_GAP (строгий `>`) |
| STOP_LOSS | `open ≤ stop` → fill по stop; `open == stop` — это STOP_LOSS |
| Нулевой объём | touch, но НИКОГДА не fill |
| TIMEOUT | точно по close дедлайна (`late_timeout=False`) |
| TIMEOUT_DELAYED | свеча дедлайна отсутствует/поздняя (execution + engine) |
| Дедлайн в VERIFIED паузе | только при покрытии полным интервалом (G-08: частичное → `FalseVerifiedNonTradingError`); resume → TIMEOUT_DELAYED close proxy |
| UNKNOWN session | никогда не claimed pause (fail-closed, включая future-dated evidence) |
| Восстановление после пропусков | gap RECOVERED; 4 независимых счётчика (G-04 точный dict) |
| Durable exit cursor | атомарность с позицией; непрерывность `bars_evaluated` — курсор НИКОГДА не пропускает бары (дырка останавливает обработку) |
| Просроченные позиции | `POSITION_OVERDUE` accounting |
| Нет будущих цен | future-наблюдения отклоняются (не-PIT, no lookahead, no same-bar exit) |
| Нет искусственных fills | нулевой объём / gap никогда не создают fills |
| Неизменность закрытых fills | `SettledFillRewriteForbidden`; коррекции только append-only |

## 3. Граничные подтверждения (важные)

- Промоушен gap **строго `>` 1800 s** — 1800 s остаётся TEMPORARY.
- `open == stop` → STOP_LOSS; STOP_LOSS_GAP требует строгого `open > stop`.
- Idle-порог строгий `>`: 600 s → SOURCE_HEALTHY, 601 s → SOURCE_IDLE_VALID.
- TTL: срабатывание на `t >= expires`.

## 4. Ограничения

- B-1 остаётся: торговые сессии Bybit неподтверждены (runtime.is_ready=False в
  prod); UNKNOWN никогда не превращается в claimed pause — fail-closed дизайн
  принят осознанно.
- TIMEOUT close proxy + нулевой объём ожидают следующий positive-volume бар —
  соответствует «zero-volume timeout waits» из assumptions_json reference run.

## 5. Вердикт

**EXECUTION_AND_EXIT_INTEGRITY_PASS** — граница 1799/1800/1801 подтверждена
буквально; все сценарии исполнения/выхода/сессий зелёные; сопутствующая
регрессия (execution 35, exit_eval 16, trading_sessions 45) без деградации.
