# 02 — Architecture & Isolation Review (IR-01)

**Дата:** 2026-07-08 · **Gate: INDEPENDENT_ARCHITECTURE_ISOLATION_PASS**

---

## 1. Проверенная топология

Кодовая база: 26 Python-модулей + 3 grafana-артефакта
(`app/research/me_inverse_short_non_crypto_prospective_oos_v1/`).
Схема соответствует заявленной: Upstream Source Capture → Canonical Source
Reader (`source_reader.py`) → Durable Source Ledger (`source_store.py`) →
PIT Classification (`classification.py`) → Admission (`admission.py`) →
4 независимых варианта (порядковые `A/B/C/D`, `protocol.VARIANTS`) →
исполнение/выходы (`execution.py`, `exit_eval.py`) → funding/учёт
(`funding.py`, `accounting.py`) → отдельная PG-схема (`store.py`) →
read-only Grafana.

## 2. Отсутствие нового Scanner / дублирования детектора ✅

- Сигналы поступают **готовыми** из canonical source
  (`research_me_upstream_coverage.source_event`, route
  `PRE_SCORING_SOURCE` — `protocol.py:40–48`); детекция в контуре
  **отсутствует**: поиск `detect/DETECT/scor*/momentum` по всему модулю даёт
  только gap-detection (`exit_eval.py`), `PARTIAL_WRITE_DETECTED`
  (`runtime.py`) и shape-разбор файлов (`replay.py`) — не детектор сигналов.
- Identity сканера фиксируется БД CHECK-ограничением миграции 104
  (`scanner = 'MOMENTUM_EXHAUSTION_REVERSE_LONG_V2'` — существующий
  детектор) и не определяется заново в коде контура.

## 3. Изоляция от V3 / OOS2 V2 / production-контуров ✅

| Проверка | Evidence | Результат |
|---|---|---|
| Собственная схема | `protocol.SCHEMA_NAME = research_me_inverse_short_non_crypto_prospective_oos`; все 15+ write-таблиц store.py:74–87 и 3 таблицы source_store.py:73–75 — только в ней | ✅ |
| Запрет dds.* | `store.py:15–16` «never dds.*»; `protocol.EXCLUDED_SOURCE_STREAMS` (`dds.me_long_v2_inverse_short_oos2_v2_event`, `dds.me_long_v2_inverse_short_v3_event`) — исключены как canonical source (Q-7) | ✅ |
| Cross-schema только чтение | `research_me_upstream_coverage.{source_event,capture_health}`, `monitoring.api_metric_sec` — только SELECT (reader + Grafana SQL) | ✅ |
| Нет записи в чужие ledger | grep `INSERT/UPDATE/DELETE/TRUNCATE` по impl: только собственные таблицы | ✅ |
| Experiment identity | `EXPERIMENT_ID`/`CONTRACT_ID` собственные | ✅ |
| Protocol fingerprint | `protocol_fingerprint()` собственный (sha256 описателя контура), `FREEZE_TIMESTAMP=None` → fingerprint unfrozen | ✅ |
| Runtime service | отдельный unit `trad-bot-me-inverse-short-non-crypto-oos-v1.service`, пользователь `tradbot_mesnco_oos`, каталог `/opt/trad_bot_mesnco_oos_release` | ✅ |
| Grafana UID | `me-inverse-short-non-crypto-oos-v1` (datasource `trad_bot_postgres`) | ✅ |
| Activation независима | `protocol.ACTIVATION_STATE='DISABLED'`, `activation_guard.py`, exit-code 3 «runtime disabled / not activated» | ✅ |

## 4. Не-влияние на действующие контуры

- **ME Inverse SHORT V3 / OOS2 V2 / Entry Quality OOS:** их таблицы
  (`dds.*`, архивный контур) не являются ни источником записи, ни
  источником сигналов; ledger-записи контур делает только в своей схеме.
- **ME Upstream Source Capture:** используется строго как источник
  (read-only consumer; least-privilege reader — детали IR-03/IR-08).
- **Scanner:** переиспользуется существующая идентичность детектора
  (см. §2) — дублирования нет.
- **Общая инфраструктура мониторинга:** `monitoring.api_metric_sec` /
  `service_sample` — только чтение в дашборде; счётчики мониторинга
  контур не пишет (панели «AWAITING_BACKEND_METRIC» — см. IR-09).

## 5. Замечания (не блокирующие гейт)

| # | Наблюдение | Provisional |
|---|---|---|
| A-1 | Заголовок дашборда `ME Inverse SHORT — NON_CRYPTO OOS V1` vs «Expected title» в постановке Phase 08 (`ME Inverse SHORT — Non-Crypto OOS V1`) — расхождение регистра/дефисов; сверяется с нормативным дизайном (док 11/16 фаз 01–04) в IR-09 | NIT? |
| A-2 | `protocol.SESSION_STATES` содержит 3 состояния, постановка IR-04 оперирует 5 (`TEMPORARY_DATA_GAP`/`UNRESOLVED_DATA_GAP` вынесены в `COVERAGE_STATES`); требуется сверка эквивалентности с контрактом 23 | IR-04 |

## 6. Вывод

Архитектура изолирована: отдельные identity/schema/service/UID/fingerprint;
нового детектора нет; записи только в собственную схему; пересечений с
V3/OOS2 V2/архивным контуром по записи не обнаружено.
**INDEPENDENT_ARCHITECTURE_ISOLATION_PASS** (замечания A-1/A-2 переносятся
в IR-04/IR-09 для содержательной проверки).
