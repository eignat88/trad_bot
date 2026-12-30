# 09 — Grafana Implementation (Phase 06.8; I-7)

**Модули:** `grafana/build_dashboard.py`, `grafana/perf_model.py`,
`grafana/__init__.py` · **Артефакт:**
`grafana/me_inverse_short_non_crypto_oos_v1.json` (385 904 bytes) ·
**Тесты:** `test_me_inverse_short_non_crypto_grafana_contract_v1.py` (20 passed)

---

## 1. Дашборд (сгенерирован и верифицирован)

```
DASHBOARD_JSON_WRITTEN: grafana/me_inverse_short_non_crypto_oos_v1.json
UID:  me-inverse-short-non-crypto-oos-v1
DATA_PANELS: 170   SECTIONS: 13
STATUS: ME_INVERSE_SHORT_NON_CRYPTO_DASHBOARD_BUILD_PASS
```

- **Ровно 170 data-панелей** (183 top-level = 170 + 13 section-row headers).
- Секция «Valuation Price (Last Price)» присутствует (проверено).
- Разделы: activation status / protocol fingerprint / freeze timestamp /
  runtime status и др. (13 секций).
- Виджеты контура (№ 7): SQL только SELECT-only, все запросы PIT-safe,
  только research-таблицы своего контура (`research_me_inverse_short_non_crypto_prospective_oos`).

## 2. Словари состояний (I-7)

Панели опираются на словари `protocol.py` (EVENT/ADMISSION/EXIT/COVERAGE/
SESSION) — контракт-тест assert-ит их соответствие 07 §4.1. Label-ы
вариантов уникальны (графана № 3, изоляция контуров).

## 3. Provisioning (deploy)

`deploy/me_inverse_short_non_crypto_oos_v1/grafana_provisioning/dashboards.yml`
— provisioning-конфигурация (draft; **публикация в production запрещена**).
UID дашборда стабилен `me-inverse-short-non-crypto-oos-v1`.

## 4. Доказательства

| Проверка | Результат |
|---|---|
| Контракт-тесты (UID, 170 панелей, словари, SELECT-only PIT SQL) | **20 passed** |
| Живая сборка `build_dashboard()` | BUILD_PASS; 170/170 data-панелей |
| Файл JSON валиден, 183 панели | ✅ (385 904 bytes) |
| Стресс-набор RC-05-1 (см. док 11) | **12 passed** |
