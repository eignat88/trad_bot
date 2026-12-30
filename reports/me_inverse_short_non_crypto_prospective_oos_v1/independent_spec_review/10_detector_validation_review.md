# 10 — Detector Validation Review (IR-10)

**Review:** Phase 05 · **Targets:** R9-анализ (19 §R9),
`MOMENTUM_EXHAUSTION_REVERSE_LONG_V2` контракт (01 §3, 05 §7.1)
**Method:** независимая оценка достаточности доказательств + повторный
анализ данных `replay.r16_signal_universe_v1` (read-only).

---

## 1. Sufficiency Assessment

**Тезис ревью (принят):** количество сигналов по классам **не** является
доказательством корректности детектора. R9-анализ (19 §R9) — descriptive
профиль потока; он подтверждает *наличие* сигнала в NON_CRYPTO пространстве,
но не *корректность* детектора на этом пространстве.

| # | Аспект | Что дал R9 | Чего не хватает | Статус |
|---|---|---|---|---|
| 1.1 | Source lineage | `original_status` распределение (SYMBOL_REJECTED 168, CAPACITY_REJECTED 100, ENTERED 54, CAPTURED 3); MATURE/RIGHT_CENSORED | lineage включает только итог исходного admission; полный payload/pattern fingerprint не анализировался | PARTIAL |
| 1.2 | Data quality | `available_at == signal_time` (0 lag) у 325/325; rename-пара SKHYNIXUSDT/SKHYUSDT | причина нулевого lag (генерация vs реальный capture) не проверена; аномалия или норма? | **UNKNOWN → F-10-2** |
| 1.3 | Session awareness | сигналы в выходные (Sat 83/Sun 34); 24/7 контракты | интерпретация: качественный ли сигнал вне сессий? не оценено | PARTIAL |
| 1.4 | Metadata changes | символы/классы из snapshot | динамика symbolType/marketRegion во времени не проверялась (rename уже найден) | PARTIAL |
| 1.5 | Symbol rename | обнаружен SKHYNIXUSDT→SKHYUSDT (и GPRO/GOOGL сходство) | политика переименования (23 §6) не валидирована на данных | PARTIAL |
| 1.6 | Weekend signal interpretation | данные есть | гипотеза «сигналы в выходные хуже» НЕ проверялась и НЕ должна использоваться как фильтр (запрет оптимизации по исторической доходности — соблюдён) | N/A (запрет) |
| 1.7 | Missing source observations | required window missing = 0 (префлайт R16) | полный повторный sweep не выполнялся (13 N-6) | PARTIAL |
| 1.8 | Production data compatibility | детектор исполняется в scanner (production lineage косвенно подтверждён R4) | поведение на live-потоке не изучалось (офлайн-ограничение) | **NOT_VERIFIED (офлайн недоступно)** |

## 2. Итог по достаточности

R9 достаточен как **начальный** скрининг (подтверждено: поток существует по
всем 3 классам, 25 инструментов, временной профиль). Для закрытия Q-13
требуется расширенная валидация (план ниже), исполняемая в Phase 06–07 в
офлайн-режиме (по историческим снапшотам) + pre-activation dry-run.

**Запрет соблюдён:** оптимизированных фильтров по исторической доходности в
спеке нет; формулировки 10/19 не содержат селекции символов.

## 3. Validation Plan (требование к Phase 06–07; не реализуется сейчас)

1. Pattern-level sanity: распределение `source_score`, `market_regime`,
   `setup_state` по классам (доступно в payload lineage).
2. Сравнение сигнатур NON_CRYPTO vs CRYPTO_PROXY: расхождения геометрии/TF.
3. Session-stratified качество: отдельно внутри/вне сессий базового рынка —
   только отчётность, без фильтрации.
4. Rename-события: прогон политики 23 §6 на SKHYNIXUSDT/SKHYUSDT.
5. Свежесть `available_at == signal_time` аномалия: проверить на live-потоке
   (Phase 10 dry-run) — capture-задержки должны быть ненулевыми.

## 4. Findings (IR-10)

| Finding ID | Severity | Evidence | Impact | Required Remediation | Acceptance Test | Blocking Phase |
|---|---|---|---|---|---|---|
| F-10-1 | MAJOR | 19 §R9 (только счётчики); §1.1–1.7 partial | «Q-13 закрыт» невозможно на текущих данных; риск принятия некачественного потока | выполнить Validation Plan (§3) до активации; Q-13 остаётся открытым до отчёта | протокол валидации + отчёт | **Activation** (и planning — Phase 06) |
| F-10-2 | MINOR | R9: `available_at − signal_time = 0` у 325/325 | либо генерация событий постфактум, либо метаданные некорректны | выяснить природу (офлайн: сравнить с live-снапшотом EQ) | проверка на живом потоке | Phase 10 dry-run |
| F-10-3 | NIT | rename-пара SKHYNIXUSDT/SKHYUSDT; GPRO/GOOGL | риск путаницы идентификаторов | fixture rename-теста | U-13 (fixture) | не блокирует |

## 5. Verdict (IR-10)

**CONDITIONAL** — R9 достаточен как скрининг, недостаточен как валидация;
Q-13 не закрыт; запрет постфактум-оптимизации соблюдён.
