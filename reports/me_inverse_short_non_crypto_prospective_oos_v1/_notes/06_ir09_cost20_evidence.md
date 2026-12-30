# 06 — IR-09 independent evidence search: exact definition of COST_20

**Scope:** read-only search of `D:\py_pro\trad_bot_research` (research project),
`D:\py_pro\trad_bot_issue373` (worktree spec repo, branch `feat/me-inverse-short-non-crypto-prospective-oos-v1`),
`D:\py_pro\trad_bot_issue373_evidence` (frozen R16/R23 scripts). No network, no DB writes.
**Question:** does any primary artifact define "COST_20" as (a) each cost component × 1.20 (+20%),
or (b) 20 bps (0.20%)/side cost stress?

---

## 0. VERDICT (summary)

1. **The ONLY primary definitions of `COST_20` found anywhere are in the current (untracked) Phase 04.1
   spec folder of the worktree, and every one of them states interpretation (a): each cost component
   multiplied by 1.20 (+20 % per component, symmetric, result in USDT).** No artifact states or implies
   interpretation (b) "20 bps per side".
2. **NO historical research artifact computes a COST_20 scenario at all.** The string `COST_20` /
   `cost_20` does not exist in `D:\py_pro\trad_bot_research` (*.py, *.sql, *.md — searched; `docs/` is
   empty, and there is no `reports/`, `sql/` or `analysis/` directory in that repo). R16/R23 code has
   **no stress-scenario support whatsoever** (costs are hard-coded module constants). The spec's claim
   that "under COST_20 all 4 variants were negative" is attributed to the Issue text (`Issue §4`), not to
   any recomputation artifact in either repository.
3. The **historical cost-stress convention of the wider ME research family** (ME SHORT A / ME_R / SRR /
   entry quality) is a third thing again: **elevated slippage 0.10 %/side** (round trip 0.31 %),
   i.e. doubled slippage — matching neither (a) nor (b).

**→ For IR-09:** interpretation (a) (×1.20 per component) is the only documented definition of
COST_20; interpretation (b) has zero primary support. But the "historical COST_20" result quoted in
`10_evaluation_criteria.md:30` is itself unevidenced in these repos (no script/SQL/commit computes it).

---

## 1. Every place COST_20 / cost sensitivity is defined or computed

All in `D:\py_pro\trad_bot_issue373\reports\me_inverse_short_non_crypto_prospective_oos_v1\`
(untracked new work — `git status --short` shows `?? reports/me_inverse_short_non_crypto_prospective_oos_v1/`;
`git log -S "COST_20" --all` in both repos returns **no commits** — the term has no committed history):

### 1.1 The definition — `10_evaluation_criteria.md` §5.3
- L129: `### 5.3 Cost Sensitivity — точные единицы (R7)`
- L133: `| COST_HISTORICAL | фактические издержки протокола: entry_fee + exit_fee (0.00055/сторона от нотационной стоимости fill) + slippage (0.0005 × reference cost) + signed funding (USDT) |`
- **L134: `| COST_20 | все компоненты издержек × **1.20** (множитель +20% к каждому компоненту отдельно); итог в USDT; тот же множитель для всех вариантов (симметрично) |`**
- L135: `| Отчёт | COST_HISTORICAL и COST_20 рядом, всегда; контраст D−A в обоих; единица — USDT / eligible signal (и USDT итогом) |`

### 1.2 `09_protocol_manifest_draft.json`
- L206: `"cost_sensitivity_scenarios": ["COST_HISTORICAL (taker 0.055%/side, slip 0.05%/side, signed funding, USDT)", "COST_20 (each cost component x 1.20, symmetric across variants, USDT)"],`
- L133-137 (execution assumptions): `"entry_fill": "close * (1 - slippage) [short adverse]"`, `"exit_fill": "reference * (1 + slippage) [short adverse]"`, `"slippage_pct_per_side": 0.05`, `"fee_pct_per_side": 0.055`, `"unit_clarity": "values above are PERCENT (0.05% slippage, 0.055% fee per side); canonical code values: slippage_fraction_per_side = 0.0005, fee_fraction_per_side = 0.00055 (R16 constants SLP/FEE)"`
- L190: `"slippage_contribution", "cost_sensitivity", ...` (mandatory metric list)

### 1.3 Owner decision — `20_owner_decision_register.md`
- L19: `| P-5 | COST_20 = каждый компонент издержек × 1.20, симметрично, в USDT | 10 §5.3 | принято |`

### 1.4 Remediation / consistency audit — `19_specification_remediation_report.md`, `21_protocol_consistency_audit.md`
- 19 L40: `закрытых = readiness floor (не power), COST_20 = ×1.20 с единицами.`
- 19 L154: `censoring policy; COST_20 = каждый компонент издержек ×1.20 (USDT);`
- 21 L36: `` | `evaluation_criteria.statistical_policy` | TBD_MDE / TBD метод | primary estimand, MDE 0.25 USDT/signal (proposal), 30d floor, COST_20 ×1.20 с единицами | R7 | ``
- 21 L99: `| 9 | COST_20 единицы | 10 §5.3 | согласовано |`

### 1.5 Use-sites in the spec
- `10_evaluation_criteria.md` L30: `- Исключение overlap-периода + сценарий COST_20 → **все 4 варианта отрицательны**.` (historical claim, source "Issue §4" per L28)
- L59-60: `- Сценарий COST_20 (повышенные издержки) — гипотеза должна выдерживать стресс издержек; в историке она не выдержала.`
- L79: `| 13 | Trading costs sensitivity | пересчёт на COST_HISTORICAL и COST_20 сценариях |`
- L150: `| Cost sensitivity | обязательный пересчёт COST_20 (§5.3) |`
- L172: `| HYPOTHESIS_SUPPORTED | критерии §7 выполнены (включая COST_20 и устойчивость) |`
- L186: `3. Устойчивость: знак D−A не меняется на COST_20 и при leave-one-symbol-out (в ≥ 80% итераций).`
- L230: `| E-2 | Исторический COST_20 провал всех вариантов повышает риск ложной поддержки — учтено обязательным сценарием §3.3 | MINOR | зафиксировано |`
- `16_grafana_panel_inventory.md` L217: `| 1217 | Cost Sensitivity | table | COST_HISTORICAL / COST_20 пересчёт |`
  (panel contract only; `17_grafana_metrics_sql_contract.md` contains **no** SQL/formula for panel 1217 — no computation code exists).

### 1.6 Not-COST_20 hits (for completeness)
- `19_specification_remediation_report.md` L177 `COSTUSDT` is a ticker symbol, unrelated.
- No occurrence of `COST_20`/`cost_20` in `D:\py_pro\trad_bot_issue373_evidence` (only 2 scripts + SHA256SUMS.csv).

---

## 2. Research project `D:\py_pro\trad_bot_research` — negative result + exact formulas found

- **`COST_20` / `cost_20`: 0 matches** in `*.py`, `*.sql`, `*.md` (repo layout: `config/ dashboard/ data/ docs/ results/ src/ tests/`; `docs/` is **empty**; there is **no** `reports/`, `sql/`, `analysis/` directory). `*.md`/`*.py`/`*.sql` searches for `20 bps|20bps|0.2%|0.002|stress|STRESS` → **0 matches**.
- No cost-sensitivity / hypothetical cost recomputation exists in the repo. `results/` contains only an
  R01 EQ-core replay audit (`summary.json` assumptions L15-21: recorded fills, STOP_FIRST, no cost scenarios).
- **Replay-engine cost constants (only cost definition in the research line):**
  - `src\replay_engine\r16_portfolio_replay_v1.py` **L24: `FEE = .00055`**, **L25: `SLIP = .0005`**;
    L36 (ASSUMPTIONS): `'fees': 'taker 0.055% both sides; slippage 0.05% both sides',`;
    L92-93 exit: `fill = ref*(1+SLIP)` / `fee = p['quantity']*fill*FEE`; L145/149 entry: `fill=b.c*(1-SLIP)` / `fee=notional*FEE`.
  - Identical in `r16_portfolio_replay_v1_0_1.py` (L24-25) and `r01_replay_engine_v1*.py` (TAKER 0.00055 / SLIPPAGE 0.0005, L18-19).
  - **No stress scenario support:** `run(signals, bars, funding, sl_pct, sizing, run_id)` exposes only
    stop-loss % and sizing; CLI args are only `--root/--db/--self-test/--dry-run` (L325-330). Costs are
    module constants — a cost-stress rerun would require editing `FEE`/`SLIP`.
  - `r23_holding_time_replay_v1.py` has **no cost constants at all** (imports `r16_portfolio_replay_v1_0_1 as base`,
    varies `base.HOLD` over (24,48,72,120)h and `sl` over (3,7,10); L29-37). No stress support.

---

## 3. Frozen R16/R23 evidence scripts (`D:\py_pro\trad_bot_issue373_evidence`) — verified exact

- `r16_portfolio_replay_v1.py` **L24: `FEE = .00055`** (= 0.055 % / 5.5 bps per side),
  **L25: `SLIP = .0005`** (= 0.05 % / 5 bps per side) — verified identical to the research-repo copy.
- ASSUMPTIONS L36: `'fees': 'taker 0.055% both sides; slippage 0.05% both sides'`.
- No stress/COST flags anywhere; R23 (`r23_holding_time_replay_v1.py`) contains no FEE/SLIP constants
  (only tolerance `0.000001` at L67) and no stress support.
- `SHA256SUMS.csv` L2-3 freezes hashes of both scripts (`B8F8…3004`, `F51E…D79F`).

---

## 4. Historical cost-sensitivity conventions in the wider ME research line (neither (a) nor (b))

The frozen ME entry-quality / SRR / ME SHORT A family uses **normal vs elevated** cost classes
(elevated = slippage doubled to 0.10 %/side), NOT a ×1.20 multiplier and NOT 20 bps:

- `app\research\me_short_a_fill_feasibility_registry_v1.json` L23-28:
  `"fee_per_side": 0.00055, "normal_slippage_per_side": 0.0005, "elevated_slippage_per_side": 0.001,
  "normal_round_trip_cost": 0.0021, "elevated_round_trip_cost": 0.0031`,
  `cost_class = NORMAL <= 0.0021 < ELEVATED <= 0.0031 < ABOVE_ELEVATED (frozen thresholds, classification only, never retuned)`.
- `app\research\prospective_registry.json` L70: `"fee_assumption": "taker 0.055% per side + 0.05% slippage per side = 0.21% round-trip"`;
  L182: `"elevated_cost_r_formula": "((entry_price + exit_price) * 0.00155) / structural_R"`;
  L655-658: `"normal_round_trip_pct": 0.0021, "elevated_round_trip_pct": 0.0031`;
  L697: `"elevated_cost_treatment": "mandatory sensitivity; negative elevated results are reported as execution fragility..."`.
- `docs\research\SRR_SHORT_EXECUTION_R_EXPANSION_PROSPECTIVE_VALIDATION_V1_PROTOCOL_2026-10-07.md` L184-198:
  `normal_cost_abs = 0.0021 * entry`, `elevated_cost_abs = 0.0031 * entry`,
  `Normal-cost metrics are the primary decision scenario. Elevated-cost metrics are mandatory sensitivity results.`
- `docs\research\ME_REVERSE_LONG_V3_FINAL_STATISTICAL_EVALUATION_V1.md` L48/L107:
  `fee 0.055%/side; normal slippage 0.05%/side; elevated 0.10%/side`; `c_normal=0.00105, c_elevated=0.00155 (fee+slippage per side)`.
- A looser convention exists only for BREAKOUT_RETEST_LONG (`docs\research\BREAKOUT_RETEST_LONG_RESEARCH_CLOSURE_V1_2026-10-02.md` L156/L168):
  `Normal round-trip cost: 0.21% of entry` / `Stressed round-trip cost: 0.71% of entry` — also not 20 bps.
- "20 bps" hits in the repo (`docs\research\HTF_BASELINE_SHORT_*`) are **level-price proximity / geometry
  band thresholds**, not costs. "break-even"/"возврата" hits are `breakeven` exit policy (DISABLED) or
  "код возврата" (return code) — no cost-sensitivity meaning.

---

## 5. Arithmetic (task item c) — what each interpretation would mean

Base execution costs (R16, verified): per side fee 5.5 bps (0.00055) + slippage 5 bps (0.0005) =
**10.5 bps/side**, round trip **21 bps (0.21 %)**.

| Scenario | Per-side cost | Round trip | vs base |
|---|---|---|---|
| COST_HISTORICAL (base) | 5.5 + 5 = 10.5 bps | 21 bps | 1.00× |
| (a) COST_20 = ×1.20 per component | 6.6 + 6 = 12.6 bps | 25.2 bps | 1.20× |
| (b) "20 bps per side" (total raised to 20 bps) | 20 bps | 40 bps | ≈1.90× |
| (b') "+20 bps added per side" | 30.5 bps | 61 bps | ≈2.90× |
| ME-family "elevated" (doubled slip) | 5.5 + 10 = 15.5 bps | 31 bps | ≈1.48× |

The two interpretations differ by a factor ≈1.6 (or 2.4 for b') in cost load — material for a verdict
that hinges on the sign of D−A under cost stress. Nothing in the repos justifies "20 bps"; the ×1.20
reading is the only one with a written definition (10 §5.3) and an owner decision (20 P-5).

## 6. Open point for the parent / IR-09

`10_evaluation_criteria.md:30` asserts a **historical** COST_20 outcome ("все 4 варианта отрицательны")
sourced to `Issue §4` — i.e. the issue text, outside both repos. No script, SQL, run row, or report in
`trad_bot_research` / `issue373` / `issue373_evidence` performs that recomputation. Either (i) the
recomputation happened outside these repos (ad-hoc, e.g. on the VPS/DuckDB), or (ii) the claim was
carried over from the Issue statement. Until the underlying computation is produced, "historical COST_20"
should be treated as **unverified provenance**, while the *definition* (×1.20/component) is documented
and owner-accepted.
