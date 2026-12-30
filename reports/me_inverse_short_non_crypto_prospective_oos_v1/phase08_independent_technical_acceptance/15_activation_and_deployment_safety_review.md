# 15 — Activation & Deployment Safety Review (IR-12)

**Дата:** 2026-07-08 · **Gate: INDEPENDENT_ACTIVATION_DEPLOYMENT_SAFETY_PASS**

---

## 1. Активация запрещена по умолчанию — многоуровневая защита

| Уровень | Механизм | Проверено |
|---|---|---|
| Env | `MESNCO_OOS_ENABLED=0` («NO database connection, NO Bybit request and NO write of any kind»); `MESNCO_OOS_ACTIVATION_STATE=DISABLED`; «Enabling … must NOT happen without a separate explicit GO (deploy / activation / freeze are all HOLD)» | ✅ env.example:4–7, 19–26 |
| CLI | `run-runtime` — «REFUSED by default»: без `--enable-activation` → `EXIT_REFUSED` (3); далее требуется `--administrative-permission` + `--approved-by` → `ActivationPacket` → `guard.enable()`; итоговый отчёт «PAPER/RESEARCH/PROSPECTIVE — no real orders» | ✅ `cli.py:246-287` |
| Guard | `ActivationGuard` — 4 блока: (1) новые позиции блокируются при DISABLED; (2) **auto-activation структурно запрещена** («activation can never flip on automatically»; `AutoActivationForbidden`); (3) freeze-только административным пакетом + ратификация нератифицированных параметров в пакете («parameter … not ratified in the activation packet»); (4) **historical backfill всегда запрещён** (`BACKFILL_REFUSED`, «pre-freeze events are never [processed]») | ✅ `activation_guard.py` |
| Protocol | `ACTIVATION_STATE='DISABLED'` (frozen default); `protocol_fingerprint()` = None до freeze («an unfrozen protocol can never claim a frozen identity») | ✅ |
| Systemd | `ExecStart … cli run-runtime` **без** флага активации ⇒ установленный сервис мгновенно завершается кодом 3 = `SuccessExitStatus=3` («runtime disabled / not activated (operator action)») | ✅ |

**Deploy ≠ activation доказана структурно**: само включение сервиса
(деплой) не может активировать контур — активация требует отдельных
явных флагов + административного пакета; план деплоя: «Каждый пункт
плана §2 требует отдельного авторизованного GO» (13_deployment_rollback_draft:64).

## 2. Env-шаблон — полнота

Нератифицированные параметры (`TBD_FRESHNESS_S`, `L_MAX_COMMIT_LATENCY_S`,
`TBD_MARK_AGE_LIMIT_S`) — **комментированы и пусты с указанием, что это
правильно** («Leaving them unset is CORRECT: the runtime refuses to use
arbitrary defaults (protocol.require_approved raises)»). Market data —
`MESNCO_OOS_MARKET_DATA_CONFIRMED=0` (provider OFF без подтверждённого
бюджета). Креденшелы — только через `EnvironmentFile` root-only /
`LoadCredential`, «NO CREDENTIALS BELONG IN THIS FILE». Предусловие —
миграции 104/105. Канонический источник — только
`research_me_upstream_coverage.source_event` («OOS2 V2 / V3 streams are
NEVER used, not even as fallback») — изоляция соблюдена.

## 3. Systemd unit

`trad-bot-me-inverse-short-non-crypto-oos-v1.service`: dedicated user
`tradbot_mesnco_oos`; `Restart=on-failure` + `RestartSec=60` +
bounded crash-loop (`StartLimitIntervalSec=600/StartLimitBurst=5`);
hardening (`NoNewPrivileges`, `PrivateTmp`, `ProtectSystem=strict`,
`ProtectHome`, `UMask=0077`); `TimeoutStopSec=30` (graceful stop);
`SuccessExitStatus=3`. Resource limits (`MemoryMax/CPUQuota/IOWeight`)
**закомментированы** до замеров (RESOURCE_LIMITS.md — PROPOSAL) —
честно, без мнимых лимитов. Хвостовой NOTE: «TEMPLATE ONLY … must NOT be
installed or enabled on the VPS without a separate explicit GO …
ACTIVATION IS DISABLED BY DEFAULT and the protocol fingerprint stays
unfrozen».

## 4. Rollback и восстановление

- Миграционный откат: `sql/rollback/104_105_…rollback.sql` (DROP SCHEMA
  CASCADE контура; изолированно; роли не дропаются) + `106_…rollback.sql`
  (см. отчёт 10).
- Данные контура append-only; rollback = удаление схемы
  («исследовательские данные воспроизводимы replay-ом») — валидно,
  т.к. IR-02 доказал бит-в-бит воспроизводимость контролей.
- Никакой auto-деятельности: no auto-freeze, no auto-backfill, no
  auto-activation (guard §1); публикация Grafana запрещена.

## 5. Матрица блокеров B-1…B-7 (независимая перепроверка)

| # | Утверждение Phase 07 | Независимый статус Phase 08 |
|---|---|---|
| B-1 | Торговые сессии Bybit неподтверждены; runtime не готов без подтверждения | **OPEN — подтверждено** (IR-04/06: доказательства источников VERIFIED_NON_TRADING требуют runtime-обвязки; TS-2 отслеживается). Закрытие — Phase 09/pre-activation |
| B-2 | `L_MAX_COMMIT_LATENCY_S` = TBD → `require_approved`; без измерений claim-ов о непотерянности нет | **OPEN — подтверждено** (IR-03 S14: гейт + wording «NO loss-freedom claim (A1-A3)») |
| B-3 | `TBD_FRESHNESS_S`/`TBD_MARK_AGE_LIMIT_S`/`MDE` нератифицированы | **OPEN — подтверждено** (IR-10/11: `UNAPPROVED_PARAMETERS` + `require_approved`) |
| B-4 | `R16_R23_PARITY_TOLERANCE_V1` `owner_approved=False` — только проверочная | **OPEN — подтверждено** (IR-02: эталон bit-exact; толерантность — вспомогательная, 0 расхождений) |
| B-5 | EXTRA_COST 5/10/20/30 bps UNAPPROVED (D-1) | **OPEN — подтверждено** (IR-10) |
| B-6 | Grafana perf — только структурная оценка; Linux-измерения не выполнялись | **OPEN — подтверждено** (IR-09: PERFORMANCE_VALIDATION_PENDING) |
| B-7 | PG-тесты только на изолированной БД; production не трогался | **OPEN — подтверждено** (IR-08; Production changes = 0 соблюдены) |

Все 7 остаются OPEN **по дизайну** до Phase 09 / ратификации владельца —
расхождений с заявлениями Phase 07 нет.

## 6. Вывод

Активация запрещена на всех уровнях (env/CLI/guard/protocol/systemd),
деплой ≠ активация доказана структурно, auto-freeze/auto-backfill
невозможны, rollback-история полна, матрица B-1…B-7 независимо
подтверждена.
**INDEPENDENT_ACTIVATION_DEPLOYMENT_SAFETY_PASS.**
