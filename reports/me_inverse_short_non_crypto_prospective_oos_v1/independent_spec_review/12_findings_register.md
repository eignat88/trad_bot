# 12 — Findings Register (IR-12)

**Review:** Phase 05 Independent Specification Review
**Формат:** Finding ID / Severity / Evidence / Impact / Required Remediation /
Acceptance Test / Blocking Phase
**Severity-правило:** BLOCKER = нарушает обязательное ограничение или не
позволяет определить корректность; MAJOR = препятствует реализации/валидации
без дополнительных решений; MINOR = недоработка пригодного к реализации
проекта; NIT = улучшение качества.

---

## 1. Полный реестр

| Finding ID | Severity | Evidence | Impact | Required Remediation | Acceptance Test | Blocking Phase |
|---|---|---|---|---|---|---|
| **F-01-1 / F-06-1** | **MAJOR** | `02:33`, `06:318`, `06:412`, `07:178` (UNIQUE `execution_cycle_id, observed_at` + `periods_charged`) vs `09:173-175`, `03:211` (UNIQUE `(position_key, funding_timestamp)`) | два конфликтующих funding-identity в нормативных документах → риск неверной дедупликации в money-пути | привести 02/06/07 к R3-identity; удалить `periods_charged` из нормативных требований | строковая сверка + UNIQUE-тест (U-11/F-15/G-04) | **Implementation (блокирует funding-слой)** |
| **F-04-1** | **MAJOR** | overlap sweep только в H2-консьюмере (config.py:265–270; миграция 096); новый источник требует его же гарантий | тихая потеря late-commit строк (прецедент дефекта OOS2-poller) | включить consumer с overlap sweep в обязательный scope Phase 06 (Minimal Extension пп.1–2) | интеграционный тест late-commit + overlap recovery | **Implementation** |
| **F-04-2** | **MAJOR** | coverage_audit ручной, heartbeat отсутствует (coverage.py:20–38); OOS2-poller дефект «stream goes dark» | молчаливое затемнение источника не детектируется автоматически | freshness gate консьюмера + scheduled coverage_audit (+ опц. gap-audit vs oos2_v2) | fault-injection «scanner stop» → алерт | **Implementation + Activation (B-2)** |
| **F-05-1** | **MAJOR** | 23 §4 п.1 (одиночный PRIMARY = instruments-info.status); эмпирика XAUUSDT (сб. 35 баров с объёмом), AAPLUSDT 24/7 | ложные VERIFIED_NON_TRADING → неверные gap/timeout решения | ≥ 2 независимых положительных источника; PIT-история статусов + announcements-канал; либо валидация адекватности (23 §8) | G-06 + контрольная выборка (0 ложных) | **Implementation (компонент) + Activation (B-1, валидация)** |
| **F-09-1** | **MAJOR** | COST_20 определение только в self-документах Phase 04.1 (10:134; 09:206; 20 P-5); research/evidence = 0 вхождений; исторический результат — только Issue §4 | статистический вердикт зависит от неуточнённого стресса (×1.20 vs 20 bps/сторона ≈ 1.6× разброс нагрузки) | ратификация точной формулы владельцем; preregistered пересчёт по trades R23; пометка 10 §2 «unverified provenance» | воспроизводимый скрипт + подтверждённая формула (до freeze) | **Testing (формула до Phase 07) + Activation (до freeze)** |
| **F-10-1** | **MAJOR** | 19 §R9 — только счётчики; §1.1–1.7 partial | Q-13 не закрыт; риск принятия некачественного детекторного потока | Validation Plan (10_review §3) до активации; Q-13 открыт | протокол валидации + отчёт | **Activation (planning — Phase 06)** |
| F-01-2 | MINOR | 15 не ссылается на 18 §4a / 19–23 | разрыв трассировки | обновить 15 | ссылки присутствуют | Implementation (не блокирует) |
| F-04-3 | MINOR | protocol.py:42 `PRE_SCORING_SOURCE` vs 09:37 `PRE_FILTER_SOURCE` | противоречие имён маршрута | сверить документацию | ревью 09 | Implementation |
| F-04-4 | MINOR | one-shot emission без outbox (orchestrator:184–234) | потеря события при failed INSERT | rejected/health контроль; recovery через повторную детекцию | fault-injection INSERT failure | Testing |
| F-04-5 | MINOR | reconciler захардкожен на V3-ledger (coverage.py:73) | аудит покрытия неприменим | параметризовать target | тест аудита | Implementation |
| F-05-2 | MINOR | 23 §6 (нет праздников KR/US) | ложные UNKNOWN/TEMPORARY | holiday-слой (hint) | fixture | Implementation |
| F-05-3 | MINOR | 23 §3 диаграмма vs текст (UNKNOWN-переходы) | двусмысленность FSM | таблица переходов | полнота таблицы | Implementation |
| F-06-2 | MINOR | 10 §5.1 (UNRESOLVED funding не в estimand) | смещение estimand при UNKNOWN-ставках | bounds-анализ (rate=0 / hist. quantile) | sensitivity-таблица | Testing |
| F-06-3 | NIT | 06 §4.10 «паттерн 102» | риск буквального переноса constraints | комментарий | ревью | не блокирует |
| F-07-1 | MINOR | 07 §5.2 hardcoded `budget_exact 304/279` | неточность | параметрическое описание | ревью | не блокирует |
| F-07-2 | NIT | `issue360_deployment_rollback_plan` PREPARED, NOT EXECUTED | деплой #360 не завершён | deployment gate Phase 09 | checklist | Deployment |
| F-08-1 | MINOR | 16 п.400 «Mark Price (ticker lastPrice)» | термин конфликтует с Bybit markPrice | переименовать «Valuation Price (Last Price)» | ревью подписей | Implementation |
| F-08-2 | MINOR | 16 §5–6 без SQL-контрактов | риск расхождения реализации | §4.10–4.11 SQL | SQL validation | Implementation |
| F-08-3 | NIT | 11 «157 панелей» vs актуальный счётчик | неточность | пересчитать | panel ID test | не блокирует |
| F-09-2 | MINOR | 10 §5 (портфельная кросс-корреляция) | недооценка CI | portfolio-level block bootstrap | симуляция покрытия | Testing |
| F-09-3 | MINOR | (см. F-06-2) | — | — | — | Testing |
| F-09-4 | NIT | 10 §2 overlap-фраза | исторический контекст без провенанса | пометить unverified | ревью | не блокирует |
| F-10-2 | MINOR | R9: `available_at == signal_time` 325/325 | природа нулевой задержки неизвестна | выяснить на live-потоке | Phase 10 dry-run | Activation (dry-run) |
| F-10-3 | NIT | rename-пара SKHYNIXUSDT/SKHYUSDT | риск идентификаторов | fixture | U-13 | не блокирует |
| F-11-1 | MINOR | 08 (нет backpressure-политики) | рост очереди при деградации | fail-closed пауза + health | fault-injection | Implementation |
| F-11-2 | NIT | 08 (RSS ориентир) | измеримость | числовой бюджет | ревью | не блокирует |
| F-11-3 | NIT | `_notes/02:407` legacy-описание | см. F-01-1 | — | — | — |
| **F-12-1** | **MAJOR (классификация)** | Phase 04.1 регистр: B-2 (stream-goes-dark мониторинг) и B-3 (overlap sweep) числятся «activation blockers» | архитектурные требования перенесены на этап активации — нарушение принципа «не переносить архитектурные блокеры реализации на этап активации» | переклассифицировать: F-04-1/F-04-2 — Implementation (+ Activation-валидация) | ревью 20/13 при следующей remediation | **Implementation** |

**Итог: BLOCKER 0 · MAJOR 7 (включая F-12-1) · MINOR 13 · NIT 7.**
(Алиасы: F-01-1 ≡ F-06-1; F-09-3 дублирует F-06-2 — считаются одним.)

## 2. Распределение по фазам (требование IR-12)

| Фаза | Условия |
|---|---|
| **Implementation blockers (Phase 06)** | F-01-1/06-1 (funding identity); F-04-1 (overlap sweep в scope); F-04-2 (freshness gate — реализация); F-05-1 (availability/PIT-компонент статусов); F-12-1 (переклассификация) |
| **Testing blockers (Phase 07)** | F-09-1 (формула COST_20 до тестов стресса); F-06-2 (unknown-rate bounds); F-04-4 (INSERT fault-injection); F-09-2 (CI-покрытие) |
| **Deployment blockers (Phase 09)** | F-07-2 (деплой #360); deployment-константы (RSS/cgroup); F-11-1 (backpressure-политика) |
| **Activation blockers (Phase 10)** | B-1 (F-05-1 валидация); B-2 (F-04-2 живой мониторинг); B-4 (статистические пороги); B-5 (Replay Acceptance); F-09-1 (пересчёт COST_20 до freeze); F-10-1 (детектор-валидация); F-10-2 (dry-run) |
| **Monitoring requirements** | freshness/dark-stream; 4 gap-счётчика; funding UNRESOLVED-visible; corpus churn; capture_health |

## 3. Definition of Done — полнота (пункты 18 §3)

DoD полностью определён (20 пунктов): п.5 («ключевые неопределённости
устранены») выполним с учётом F-реестра; п.17 («статистика и риски
зафиксированы») — с коррекцией COST_20; п.20 («Phase 06 не начинать»)
соблюдён. Претензий к полноте DoD нет; выполнение — условное до MAJOR.
