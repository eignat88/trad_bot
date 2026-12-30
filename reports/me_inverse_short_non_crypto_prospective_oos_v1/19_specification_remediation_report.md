# 19 — Specification Remediation Report (Phase 04.1)

**Experiment ID:** `ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1`
**Issue:** [#373](https://github.com/eignat88/trad_bot/issues/373) (Phase 04.1 Remediation)
**Baseline commit:** `37d107dcc5944e973f27f980459d56b8196532fe`
**Рабочая директория:** `D:\py_pro\trad_bot_issue373`
**Исходный статус:** `PHASE_01_04_CONDITIONAL` → итоговый вердикт в конце документа

---

## Executive Summary

Phase 04.1 выполнила десять remediation-направлений R1–R10. Ключевые
результаты:

- **R1 (Reference DB — закрыт):** research.duckdb доступен read-only; в базе
  существует **ровно один** R16 run `20261228T151707Z_b4ad73bb` (run-id из
  Issue `…151543Z_a140d1e1` в базе **отсутствует** — описка). Байтовая
  провенанс-цепочка подтверждена: `source_sha256` R16 = SHA256
  `r16_portfolio_replay_v1_0_1.py`, R23 = составной хеш с тем же base-модулем.
  Точные неокруглённые значения A/B/C/D извлечены; допуски parity определены.
- **R2 (Trading Sessions — контракт готов):** 5-состоянная модель
  доступности с PRIMARY-источником `instruments-info.status` (поле существует,
  PIT-снимки); активационный blocker сохранён до внедрения/валидации
  источника.
- **R3 (Funding — исправлено):** правило «whole backlog settles once at first
  observed rate» **удалено** из манифеста; модель per-timestamp obligations
  с исторической ставкой каждого timestamp; R16-parity и будущий Exchange
  Parity контракт разделены; заявлений parity нет.
- **R4 (Upstream — аудит завершён):** 8 свойств доставки проверены по коду
  (см. §R4); «exactly-once polling» **не** подтверждён и заменён на
  «at-least-once + idempotent capture»; подтверждена зависимость потока от
  OOS2 V2 runtime (**top risk**); найден дефект late-commit пропуска.
- **R5 (#372 — включён):** финальный отчёт R25 учтён (счётчики разделены на
  4 класса; курсор от момента входа; acceptance-сценарии G-01…G-07).
- **R6 (Grafana — исправлено):** naming rule «Mark Price (ticker lastPrice)»;
  V3-дашборд не блокер; gate `GRAFANA_DASHBOARD_VALIDATION_PASS` сохранён.
- **R7 (Evaluation — усилено):** primary estimand в USDT/eligible signal,
  MDE 0.25 (proposal) с обоснованием мощности по дисперсиям R23, 30d+60
  закрытых = readiness floor (не power), COST_20 = ×1.20 с единицами.
- **R8 (Manifest — аудит пройден):** 8 проверок; исправления задокументированы
  в 21; frozen fingerprint не вычислялся.
- **R9 (Detector — offline-анализ готов):** поток сигналов подтверждён по
  всем 3 классам (см. §R9).
- **R10 (Документация):** артефакты 19–23 созданы; счётчики рисков
  приведены к единообразию; SHA256 пересчитаны.

---

## R1 — Historical Replay Reference → `22_reference_database_verification.md`

- БД открыта read-only без обхода блокировок (процессы не завершались).
- **Авторитетный R16 Run ID: `20261228T151707Z_b4ad73bb`** (Q-1 закрыт).
- **Primary reference A/B/C/D: R23 `R23_20261228T160005Z_17b9f6c7`**;
  R16 run — перекрёстная проверка (NC10_FIXED ≡ NC10_H120 и
  NC3_FIXED ≡ NC3_H120 до 1 ULP).
- SHA256 `r16_portfolio_replay_v1_0_1.py` =
  `2D3E092CB8AA0C1A040BC1214F037D0C58A464D00527E14D5EDD01EC53CC3C4E`;
  совпал с `runs.source_sha256` (байтовая провенанс-цепочка доказана; Q-2 закрыт).
- v1 vs v1.0.1: diff = persist-обёртка + VERSION; execution-семантика
  идентична (self-test обоих PASS).
- Точные значения (полные цифры — 22 §4): A 125.144585009606 / B 300.30392456005126 /
  C 336.6908655906819 / D 288.6335091714896 (closed_net_pnl); все 17 метрик
  зафиксированы.
- Допуски (Q-3 закрыт): счётчики exact; деньги abs 1e-9 / rel 1e-12;
  производные 1e-9; exit-reason exact.

## R2 — NON_CRYPTO Trading Sessions → `23_non_crypto_trading_session_contract.md`

- Состояния: TRADING_AVAILABLE / VERIFIED_NON_TRADING / TEMPORARY_DATA_GAP /
  UNRESOLVED_DATA_GAP / UNKNOWN; порог TEMPORARY→UNRESOLVED = **30 мин**
  (preliminary).
- PRIMARY-источник: `instruments-info.status` (поле подтверждено в
  снапшотах; дополнительно `underlyingTicker`, `isPreListing`, `launchTime`;
  `symbolType`/`marketRegion` для классификации). Вторичные/поддерживающие:
  ticker, свечи; календарь базового актива — только hint.
- Запреты R2 соблюдены: отсутствие свечей / zero-volume / последняя котировка
  — не самостоятельные доказательства паузы.
- Правила timeout при закрытом рынке / возобновлении / неопределённости
  определены (без фабрикаций, TIMEOUT_DELAYED с тегом `late_timeout`).
- **Activation blocker сохранён** до внедрения и валидации PRIMARY-источника.

## R3 — Funding Backlog Correction

- Удалено: `whole backlog settles once at first observed rate` (09; 03 §4.15.1;
  08 §3.3).
- Введено: obligation на `(position_key, funding_timestamp)`; историческая
  ставка своего timestamp; UNKNOWN → UNRESOLVED; запрет zero-fill и подмены
  ставками; атомарное идемпотентное погашение; signed reconciliation
  (панель 814); per-instrument расписание.
- Раздельно: R16-parity модель (только replay) vs будущий Exchange Parity
  контракт (#357 TBD). Заявлений подтверждённого Exchange Parity нет.

## R4 — Upstream Source Delivery (аудит по коду; детали — `_notes/04_upstream_delivery_audit.md`)

| Свойство | Статус | Ключевое |
|---|---|---|
| PRE_FILTER_SOURCE completeness | VERIFIED_WITH_QUALIFICATION | публикация из pre-dedup `scored` (orchestrator.py:311–315); НО capture-gates (capture.py:207–273) и failed INSERT одноразового события теряют его навсегда |
| Независимость от admission исходной стратегии | VERIFIED | post-gate колонки игнорируются (source_integration.py:178–182) |
| Зависимость от OOS2 V2 runtime | **VERIFIED — TOP RISK** | capture только в scanner-процессе при RUNNING + byte-identical fingerprint; остановка/архив/drift → поток молча гаснет |
| Capture continuity / late commits | VERIFIED_WITH_QUALIFICATION | late-COMMIT строки пропускаются навсегда (нет overlap sweep, в отличие от H2-пайплайна issue312); риск #2 |
| Atomic cursor persistence | VERIFIED_WITH_QUALIFICATION | курсор durable, но НЕ в той же транзакции, что события → crash-window = at-least-once redelivery (идемпотентно) |
| Duplicate delivery | VERIFIED | deterministic PK + `redelivery_count++` |
| Restart recovery | VERIFIED | unacked redelivery; HOLD/BACKFILL_REFUSED |
| No historical backfill | VERIFIED | CHECK + PRE_FREEZE + boundary enforcement |

**Заявления:** «exactly-once polling» нигде не подтверждается кодом и в
спецификации заменено на **«at-least-once polling + idempotent capture»**
(требование R4 выполнено). Запрет объединения V3 и OOS2 V2 потоков сохранён.
Дополнительные риски: freeze-boundary асимметрия (consumer freeze ≤ upstream
freeze), app-clock `captured_at`.

## R5 — Issue #372 Evidence (R25 final report, 2026-12-28)

Учтён вердикт `R25_EXIT_GAP_AUDIT_COMPLETE / METRIC_SEMANTICS_ISSUE_CONFIRMED /
NO_CONFIRMED_CRITICAL_EXIT_PATH_DEFECT / HISTORICAL_PNL_IMPACT_INDETERMINATE`:
- Метрика `unresolved_exit_gaps = len(self._exit_gaps)` (смешение TEMPORARY и
  UNRESOLVED) — в новом контуре 4 независимых класса счётчиков (07 §7.2 п.8):
  current TEMPORARY / current UNRESOLVED / historical episodes / cumulative
  observations (70 696 наблюдений ≠ эпизоды; pending range 2645 мин ≠ простой).
- Durable cursor создаётся в транзакции входа (legacy-reconstruction по
  TP1-минуте дефект A/SOXLUSDT 927 vs 1934 — запрещён).
- Включены acceptance-сценарии G-01…G-07 (18 §4a): restart, gap recovery,
  overdue timeout, counter separation, gap-after-deadline, trading pause,
  unknown availability.
- Правовой итог R25 принят: не считать P0 подтверждённым критическим
  дефектом; финансовый вывод исторически неопределён — не используется как
  доказательство.

## R6 — Grafana Specification Correction

- Naming rule: оценка = ticker `lastPrice`, подписи «Mark Price (ticker
  lastPrice)»; Bybit `markPrice` не заявляется (17 §4.2, 16 п.400, 11 §6).
- Equity valuation completeness / unrealized PnL / funding reconciliation /
  historical as_of / common time range / durable gap metrics / независимые
  балансы A–D / unknown≠zero / производительность / read-only — все в
  контрактах 11/16/17 (§-ссылки — 15 трассировка).
- «V3 OOS Dashboard» — **не блокер** (требования покрыты EQ/OOS V1/V2 +
  20 правил PR #371); 11 G-1 закрыт.
- Обязательный gate: `GRAFANA_DASHBOARD_VALIDATION_PASS` (Phase 07–08).

## R7 — Evaluation Criteria (10 §5 обновлена)

- Primary estimand: `E[net_pnl_D − net_pnl_A]` per eligible signal
  (USDT/signal; paired по source_event; ноль для невошедших) — единый поток
  eligible signals.
- Минимальные условия: **30 календарных дней + 60 закрытых на вариант** —
  явно помечены как readiness floor, **не** доказательство мощности.
- Обоснование мощности: дисперсии R23 (A: n=72, SD 40.17 USDT; D: n=94,
  SD 22.13); исторический контраст +0.502 USDT/signal; MDE proposal 0.25
  USDT/signal; финал — симуляцией до freeze; кластеров ≤ 25 — ограничитель.
- Cluster-aware (symbol) + time-block bootstrap; зависимость вариантов —
  paired; multiple comparisons (primary без поправки, secondary Holm);
  censoring policy; COST_20 = каждый компонент издержек ×1.20 (USDT);
  запрет ретроспективного выбора победителя.

## R8 — Protocol Manifest Integrity → `21_protocol_consistency_audit.md`

8 проверок пройдены (JSON/идентификаторы/implementation identity/reference
run IDs/единицы/canonical JSON + fingerprint coverage/противоречия/SHA256).
Исправлены 9 полей (см. 21 §2). **Frozen fingerprint не вычислялся** —
`protocol_fingerprint: null` сохранён.

## R9 — NON_CRYPTO Detector Analysis (offline; `replay.r16_signal_universe_v1`, снапшот 20261225T134107Z_v3_oos2)

**Поток сигналов присутствует по всем трём классам:**

| Класс | Сигналов | Инструментов |
|---|---:|---:|
| EQUITY | 183 | 15 |
| ETF | 70 | 7 |
| COMMODITY | 72 | 3 |
| **NON_CRYPTO всего** | **325** | **25** |

**Распределение по инструментам (top):** ANTUSDT 35, QQQUSDT 35, XAUUSDT 31,
MSTRUSDT 30, CLUSDT 28, SPCXUSDT 26, MUUSDT 22, NVDAUSDT 20, SNDKUSDT 17,
XAGUSDT 13; хвост: AAPLUSDT 2, SKHYUSDT/CBRSUSDT/COSTUSDT/INTCUSDT по 1.

**Временная концентрация:** период 2026-11-19…2026-12-25; пики 2026-12-19
(45), 2026-12-17 (37), 2026-12-12 (27); по часам UTC — равномерно 8–23/час;
**по дням недели: Sat 83, Fri 80, Sun 34** — детектор активен в выходные при
закрытых базовых рынках (контракты торгуются 24/7 — сверить с 23).

**Поведение около подтверждённых торговых пауз (эмпирика свечей):**
AAPLUSDT — 1m-бары 24/7 (воскресенье: 1440 баров, 333 zero-volume);
XAUUSDT — суббота только 35 баров. Сигналы приходят и в паузах; отсутствие
свечей ≠ отсутствие сигнала — модель 23 обязана классифицировать эти
интервалы.

**Lineage:** `original_status` исходного стрима: SYMBOL_REJECTED 168,
CAPACITY_REJECTED 100, ENTERED 54, CAPTURED 3 (исходный admission V3/OOS2 —
игнорируется новым контуром); maturity: 293 MATURE / 32 RIGHT_CENSORED;
`available_at == signal_time` у всех 325 (ready = ceil(signal)+1m единообразно).

**Data quality:** 25 символов; **обнаружен переименованный/дублирующий
идентификатор SKHYNIXUSDT / SKHYUSDT** (10 и 1 сигнал) — подтверждает
требование rename-обработки (23 §6). Оптимизированные фильтры по исторической
доходности **не добавлялись** (запрет соблюдён).

**Вывод:** детектор технически производит NON_CRYPTO сигналы по всем
классам; вопрос качества сигнала остаётся исследовательским (Q-13); для
Phase 06–07 предлагается расширенный offline-прогон того же типа + контроль
ложных `VERIFIED_NON_TRADING` (23 §8).

## R10 — Documentation Consistency

- Созданы: 19 (этот), 20 (`20_owner_decision_register.md`),
  21, 22, 23.
- Актуализированы: 03 (§4.15.1 funding models), 07 (§7.2 R5/счётчики/курсор),
  08 (§3.3 funding), 09 (исправления 21 §2), 10 (§5 estimand/MDE/units),
  11 (§6 naming, G-1 закрыт), 16 (400/1000–1003b), 17 (§4.2 naming, §4.7
  counter classes), 18 (§4a сценарии), 13 (реестр рисков), 14 (addendum).
- **Единые счётчики рисков (финал Phase 04.1):** BLOCKER 1 · MAJOR 7 ·
  MINOR 6 · NIT 3 (см. 13 §3; расхождения счётчиков между 13 и 14 устранены).
- SHA256 пересчитаны (`SHA256SUMS_phase04_1.csv`).

## Implementation Blockers vs Activation Blockers (явно)

| Класс | Блокеры |
|---|---|
| **Блокеры реализации (Phase 06)** | Q-7 (canonical upstream stream decision); детали #372 уже не блокируют; отсутствуют — реализация может начинаться после утверждения спецификации |
| **Блокеры активации (Phase 10)** | **B-1**: PRIMARY-источник `VERIFIED_NON_TRADING` не внедрён/не валидирован (23 §9); Q-5 критерий не утверждён; M-7a: мониторинг «stream goes dark» (OOS2 V2 dependency) не внедрён; overlap sweep (late-commit) не внедрён; MDE/статистические пороги не утверждены окончательно |

## Discovered Contradictions (сводно новых)

| # | Условие | Уровень | Действие |
|---|---|---|---|
| X-1 | OOS2 V2 dependency: поток гаснет молча при остановке/архиве upstream | MAJOR (top risk) | мониторинг + alerts; в 20 — решение о lifetime upstream |
| X-2 | Late-commit пропуск курсора (нет overlap sweep) | MAJOR | bounded overlap sweep (паттерн H2 issue312) в Phase 06 |
| X-3 | Failed INSERT одноразового события теряет его | MINOR | error sink + counter (710) |
| X-4 | Freeze-boundary асимметрия (consumer freeze ≤ upstream freeze) | MINOR | требование: freeze consumer ≤ freeze upstream |
| X-5 | SKHYNIXUSDT/SKHYUSDT идентификаторы | MINOR | rename-обработка (23 §6) |

## Final Verdict — Phase 04.1

`PHASE_04_1_CONDITIONAL`

Все 10 направлений R1–R10 отработаны; противоречия Phase 01–04 устранены или
явно классифицированы; новые документы 19–23 созданы; SHA256 пересчитаны.
Однако без решений владельца остаются: Q-7 (выбор канального потока — блокер
реализации), активационный blocker B-1 (источник VERIFIED_NON_TRADING),
X-1/X-2 (митигации реализации), статистические пороги (MDE финализация).
**Готов к Phase 05 Independent Specification Review**; реализацию (Phase 06)
не начинать; активация невозможна до закрытия activation blockers.
