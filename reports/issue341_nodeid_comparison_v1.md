# BYBIT_LIMITER_TELEMETRY_HARDENING_V1 (#341) — failed/error node-ID comparison: BASE vs HEAD

**BASE:** `5c922098f62a0de77bae87b432e1db405c868e35` (`origin/main`, merge PR #346)
**HEAD:** `feat/issue341-telemetry-gap-closure-v1`
**Метод:** полный прогон `pytest tests -q --continue-on-collection-errors --junitxml=...` в обоих worktree
(`reports/issue341_junit_base.xml`, `reports/issue341_junit_head.xml`). `--continue-on-collection-errors`
обязателен: обе стороны несут **одни и те же** 5 предсуществующих ошибок сборки, не связанных с изменением
(`tests/test_me_r_v3_*` — требуют PostgreSQL; `tests/test_operations_monitor_retention.py` — `import fcntl`
(Linux-only); `tests/test_srr_short_r_expansion_candle_path_integrity_audit_v1.py` — отсутствует
`tools.research...`). Эти узлы присутствуют в ОБОИХ прогонах и должны совпасть в сравнении.

**Критерий приёмки:** множество failed/error node-ID (`classname` + `name` из JUnit XML) в HEAD
НЕ содержит ни одного узла, отсутствующего в BASE («NEW IN HEAD» = 0).

## Сниппет сравнения (независимая перепроверка)

```powershell
# тот же алгоритм закоммичен как воспроизводимый инструмент:
& <venv>\Scripts\python.exe reports\issue341_compare_junit_nodes_v1.py `
    reports\issue341_junit_base.xml reports\issue341_junit_head.xml
# exit code 0 <=> NEW IN HEAD == 0
```

## Результаты

- Полные прогоны: BASE `75 failed, 8691 passed, 470 skipped, 173 errors` (1621 s);
  HEAD `74 failed, 8713 passed, 470 skipped, 173 errors` (1614 s).
- Множества failed/error node-ID (по `reports/issue341_compare_junit_nodes_v1.py`):
  BASE **248** узла, HEAD **247** узлов.
- **NEW IN HEAD (0)** — ни одного нового failed/error узла относительно BASE.
  Критерий приёмки выполнен.
- 1 узел присутствует в failed-наборе BASE и отсутствует в HEAD:
  `tests.test_issue253_limiter_deny_propagation_v1::test_recovery_allows_the_same_entrypoint_after_cooldown`.
  Доказано, что это **предсуществующая флаки/порядко-зависимая** особенность, а не
  результат изменения: изолированный прогон одного и того же узла **падает в ОБОИХ
  деревьях** (BASE и HEAD, `1 failed in 0.34s`), т.е. поведение узла от diff'а не
  зависит; в полных прогонах он зависит от тайминга/порядка (оба прогона шли
  параллельно). Узел не затрагивает изменённые файлы.
- 5 предсуществующих ошибок сборки присутствуют в обоих прогонах идентично
  (`--continue-on-collection-errors`; `import fcntl` / `tools.research...` /
  PostgreSQL-зависимые `test_me_r_v3_*`).

**Итог: no new failed/error node IDs vs BASE = 0.**
