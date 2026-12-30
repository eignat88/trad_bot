# 06 — Classification & Trading Sessions Review (IR-04)

**Дата:** 2026-07-08 · **Gate: INDEPENDENT_CLASSIFICATION_SESSIONS_PASS**

---

## 1. Нормативная база

- `23_non_crypto_trading_session_contract.md` (статус: КОНТРАКТ ЧЕРНОВИК)
- `tests/fixtures/rename_skhynix.json` (U-13) — обязательный rename-фикстур
- Код: `classification.py`, `trading_sessions.py`, `protocol.py`

## 2. Классификация инструментов

| Требование | Реализация | Верификация |
|---|---|---|
| EQUITY/ETF/COMMODITY только по метаданным (`symbolType`/`baseCoin`/`underlyingTicker`/`fullName`/`name`), не по названию | `_classify_tokens` — CLASS tier по метаданным-полям; тикер-нейм-хевристики запрещены (`classification.py:9–16`) | ✅ C01: `GOLDUSDT`/`NVDAUSDT` без метаданных → никогда не CLASS tier |
| CRYPTO_PROXY по contract-form/underlying токенам (usdt-linear-inverse) | CRYPTO tier → `CRYPTO_PROXY`; `quoteCoin=USDT` не отменяет EQUITY (`:24`) | ✅ C01 (form-based CRYPTO_PROXY — документированный precedent 02) |
| UNKNOWN при неполном/противоречивом/будущем/устаревшем метадате (>24h) | `_fail_closed` + `METADATA_STALE`/`METADATA_FROM_FUTURE` | ✅ C03/C04 |
| Приоритет при противоречии | детерминированный порядок полей (CLASS tier первый) | ✅ C05 |
| Fail-closed admission при UNKNOWN | `CLASS_ADMISSION['UNKNOWN']='REJECTED'` | ✅ C12 |
| Rename → НОВАЯ identity, провенанс сохраняется, никаких автослияний | `HistoryRecorder.rename()`: append-only пары `RENAME_PREVIOUS_IDENTITY`/`RENAME_NEW_IDENTITY`; `renamed_from`+`renamed_from_instrument_id`; `instrument_identity('SKHYNIXUSDT') != instrument_identity('SKHYUSDT')` | ✅ C06 + fixture (103 tests) |
| История append-only, неизменяемость прошлых решений | только append, seq растёт | ✅ C06 |

Фикстура `rename_skhynix.json` проверена построчно: ожидания
`same_contract_after_rename=false`, `history_change_kinds` (INITIAL /
RENAME_PREVIOUS_IDENTITY / RENAME_NEW_IDENTITY / CONTRACT_CHANGE) и
spec-fingerprint continuity (tickSize 0.01→0.001) — покрыты
`test_me_inverse_short_non_crypto_classification_v1.py` (в т.ч.
end-to-end `test_rename_pair_end_to_end`).

## 3. Торговые сессии (модель из 5 состояний)

**A-2 РАЗРЕШЕНА:** контрактные 5 состояний реализованы без потери семантики
как (session_state × gap_state):

| Состояние контракта | Реализация |
|---|---|
| `TRADING_AVAILABLE` | `protocol.SESSION_STATES` (свежий A='Trading' + свежая цена) |
| `VERIFIED_NON_TRADING` | `protocol.SESSION_STATES` (правила §4.1 i/ii/iii) |
| `UNKNOWN` | `protocol.SESSION_STATES` (fail-safe, как TEMPORARY) |
| `TEMPORARY_DATA_GAP` | gap-state `TEMPORARY` в `exit_gap_ledger` (`CandleCoverage`) |
| `UNRESOLVED_DATA_GAP` | gap-state `UNRESOLVED` там же; resolution=`VERIFIED_NON_TRADING` |

Проверено C11: session-словарь = ровно 3 значения; gap-словарь = ровно
`{TEMPORARY, UNRESOLVED}`; суммарно 5. «Candles != session; status != session;
the base-asset calendar is NEVER the [session]» (`trading_sessions.py:14`).

### VERIFIED_NON_TRADING — правила доказательств (нормативно 23 §4.1)

| Путь | Условие | Проверка |
|---|---|---|
| (i) Halt-анонс (F), покрывающий интервал | `covers(interval)` + провенанс | ✅ C07 |
| (ii) Две PIT-снапшоты статуса (A), фланкирующие интервал | `status ∈ {Break, Closed}`; `observed_at ≤ start` и `≥ end`; решение PIT | ✅ C07 (decision_time после post-снапшота — PIT-корректно) |
| (iii) Pre-launch (B) | `launchTime ≥ интервал.конец` | ✅ C07 |
| **Запрещённые основания** | календарь/выходные, пропуск свечей, нулевой объём, «API молчит», неизменная цена | ✅ C08: ни один из 5 случаев не даёт `VERIFIED_NON_TRADING` |
| Нулевой объём свечи | валиден как touch, НИКОГДА как fill (`:485–490`) | ✅ код + C08 |
| Противоречащие торги внутри интервала | свежая цена/ненулевой объём → отмена `VERIFIED` | ✅ C10 |
| Будущие данные (PIT) | `observed_at > decision_time` не участвуют | ✅ C09 |
| Нет доказательств | fail-closed `UNKNOWN` (никогда не пауза) | ✅ C08/C10 |

## 4. Независимая проверка

Harness `evidence/ir04_classification_sessions.py`: **12/12 PASS**
(`evidence/ir04_classification_sessions.json`). Свежий прогон suites
`classification_v1` + `trading_sessions_v1`: **103 passed** —
расхождений с моими проверками нет.

## 5. Замечания

| ID | Серьёзность | Описание | Статус |
|---|---|---|---|
| A-2 (архит.) | NIT → **закрыта** | 3 vs 5 состояний — эквивалентное разложение (session × gap), доказано C11 | resolved в Phase 08 |
| TS-2 (контракт) | MINOR (из 23 §7) | Source F (анонсы Bybit) offline → halts = `UNKNOWN`; внедрение F — этап раскатки | остаётся открытой, tracked |
| B-1 | BLOCKER (Phase 07) | Источники `VERIFIED_NON_TRADING` (A/B/F) требуют runtime-внедрения в перспективном контуре; движок правил полон и проверен | **остаётся OPEN**; закрытие — Phase 09 (live-источники + критерий «0 ложных VERIFIED_NON_TRADING») |

## 6. Вывод

Классификация fail-closed и PIT-корректна; rename никогда не сливает
identities (SKHYNIXUSDT/SKHYUSDT доказаны end-to-end); модель 5 состояний
реализована; `VERIFIED_NON_TRADING` достижим только через достоверные
источники A/B/F — запрещённые основания исключены независимой проверкой.
**INDEPENDENT_CLASSIFICATION_SESSIONS_PASS.**
