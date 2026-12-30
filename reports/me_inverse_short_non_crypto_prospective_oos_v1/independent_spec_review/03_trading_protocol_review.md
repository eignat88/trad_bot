# 03 — Trading Protocol Review (IR-03)

**Review:** Phase 05 · **Method:** независимое чтение frozen-скриптов
(`D:\py_pro\trad_bot_issue373_evidence\*.py`) и сверка со спекой
(03/05/09/22). Ссылки — file:line первичного кода.

---

## 1. Variant Matrix

| Параметр | A | B | C | D | Источник первичного кода | Статус |
|---|---|---|---|---|---|---|
| SL | 10% | 3% | 10% | 3% | R23 решётка `stop_loss_pct=[3,7,10]`; run-сет `sl_pct` в summary (10/3) | **VERIFIED** |
| TP | 10% FULL | 10% | 10% | 10% | target = `entry_fill*0.9` (R16:152 area; `target_price` в trades) | **VERIFIED** |
| Holding | 120h | 120h | 24h | 24h | `deadline = entered_ms + HOLD`; summary-сет (120/24) | **VERIFIED** |

## 2. Common Parameters

| Параметр | Спека | Первичный код | Статус |
|---|---|---|---|
| Virtual balance | 10000 USDT | `INITIAL = 10_000.0` (r16:23) | **VERIFIED** |
| Sizing | FIXED | `FIXED: notional = cash*0.05` (r16:147) | **VERIFIED** |
| Notional | 5% баланса | `0.05` (r16:147) | **VERIFIED** |
| Capacity | 12 | `CAP = 12` (r16:22) | **VERIFIED** |
| Cooldown | 12h от входа | `COOLDOWN = 12*H`; anchor `last_entry` (вход) (r16:21,135–136,159) | **VERIFIED** |
| Admission TTL | 120 min от signal_time | `TTL = 120*M`; `expires = signal_us + TTL*1000` (r16:19,60) | **VERIFIED** |
| 1 позиция/символ | да | `SYMBOL_ALREADY_OPEN` (r16:134) | **VERIFIED** |

## 3. Execution Semantics (точечная сверка)

| Требование | Первичное доказательство | Статус |
|---|---|---|
| Entry timing | `ready = ceil(available_at→минуту)+1m` (r16:56 `def ready`); обработка `signals[i].ready<=t` (r16:125) | **VERIFIED** |
| Entry fill | `fill = b.c*(1-SLIP)` — close завершённого бара (r16:145) | **VERIFIED** |
| Exit timing / fills | exit reference → `ref*(1+SLIP)`; self-test подтверждает стоимость | **VERIFIED** |
| SL_FIRST | порядок проверки: stop-ветка ДО TP-ветки (r16:115–119); self-test same-bar | **VERIFIED** |
| STOP_LOSS_GAP | `max(b.o, stop)`; причина GAP при `open > stop` (r16:117) | **VERIFIED** |
| Zero-volume candles | no-fill; timeout ждёт (self-test r16:298–301: позиция остаётся OPEN) | **VERIFIED** |
| TIMEOUT / TIMEOUT_DELAYED | `t==deadline` → TIMEOUT, иначе TIMEOUT_DELAYED (r16:121) | **VERIFIED** |
| Fees | `FEE = .00055` (r16:24); fee = notional×FEE / qty×fill×FEE (r16:93,149) | **VERIFIED** |
| Slippage | `SLIP = .0005` (константа; `fees: 0.05% both sides` r16:36) | **VERIFIED** |
| Equity accounting | `equity = cash + unrealized` (r16:163,190); peak/DD (164–165) | **VERIFIED** |
| Right-censored | `right_censored_cutoff: no forced closing` (r16:34); статусы OPEN / `RIGHT_CENSORED` (r16:174) | **VERIFIED** |
| No lookahead | availability-check (`s.signal_us<=s.available_us`, r16:206); future-fail (r16:38); self-test no-look-ahead (r16:303–310) | **VERIFIED** |
| Undefined PF | `profit_factor = gains/losses if losses else None` (r16:190) — NULL, не фиктивное число | **VERIFIED** |
| Cash identity | `expected_cash = INITIAL + Σnets + Σ(funding_signed − entry_fee)(open)` (r16:184) | **VERIFIED** |

## 4. Findings (IR-03)

| Finding ID | Severity | Evidence | Impact | Required Remediation | Acceptance Test | Blocking Phase |
|---|---|---|---|---|---|---|
| F-03-1 | NIT | Опечатка в словаре статусов спеки: `SYMBOL_COOLDOWN_12H` фигурирует и как причина, и как «status» в некоторых таблицах 07 (двойная роль status/status_reason) | риск неверной реализации словаря | унифицировать словарь status→status_reason (07 §4) | таблица словаря единообразна | не блокирует |
| F-03-2 | NIT | В спеке не везде явно указано, что `win_rate` хранится в % (фиксировано только в 22) | риск ошибки метрик | добавить в контракт 17 | поле-подпись в SQL | не блокирует |

## 5. Verdict (IR-03)

**PASS** — все параметры вариантов и 14 execution-семантик подтверждены
первичным кодом frozen-скриптов; расхождений со спекой нет.
