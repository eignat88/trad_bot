"""Create the GitHub PR for the MDV1 FINAL INTEGRATION (Issue #343).

One-shot helper, same pattern as ``create_pr_343.py``: uses stored git
credentials (``git credential fill``) and POSTs to the GitHub pulls API.
The sandbox this was authored in has NO GitHub credentials (documented
environment blocker in IMPLEMENTATION_STATUS.md), so run this from an
environment with PR-write scope after pushing:

    git push -u origin feat/issue343-mdv1-final-integration-v1
    python analysis/issue343_impl/create_pr_343_final_integration.py

If the API still returns 403 (token without PR-write scope), create the
PR from the compare URL in the error message / printed below.
"""
import json
import subprocess
import urllib.request

BRANCH = "feat/issue343-mdv1-final-integration-v1"
BASE_SHA = "2bf5f8e66585d12a1d97a52be8e66a3962b9ab12"

COMPARE_URL = (
    "https://github.com/eignat88/trad_bot/compare/main..."
    f"{BRANCH}?expand=1"
)

body = """## Summary
Final integration of **SHARED_MARKET_DATA_CACHE_V1 (MDV1)** (parent issue #331, Draft PR #343, task Issue #343) on top of current `main` (`2bf5f8e66585d12a1d97a52be8e66a3962b9ab12`), with the Codex review findings fixed. Supersedes Draft PR #343 (`feat/issue343-mdv1-clean`); re-validates compatibility with PR #340 and PR #345. **PR #342 Funding Optimization is NOT included.** Refs #343, #345, #331.

### What is in the branch (47 files, +21 627 lines, no deletions)
1. **MDV1 core** (`app/market_data/mdv1/`): canonical cache key `MDV1|exchange|category|symbol|interval|window_kind|window_spec`; bounded atomic file store (checksum + `config_fingerprint` + TTL + retention); cross-process single-flight lease (TTL + dead-pid crash recovery); fail-closed provider facade (closed-only bars, decision cutoff / PIT, freshness gates, forming-bar separation, funding tri-state anti-substitution); `mdc_*` metrics + `BYBIT_API_CALL` cross-check.
2. **Native 30m candle source** (`candle30.py`) for #330 — **BUILT, NOT ACTIVATED**: turnover-preserving raw parse, closed-only :00/:30 grid, REJECT gaps/dupes/off-grid, 2x15m mandatory + 6x5m reserve cross-check.
3. **Adapters** (Scanner / ME V3 / ME OOS2 V2 / Research) — default-OFF activation flags.
4. **Codex review fixes** (commit `94f8ebc`) — see the dedicated section below.
5. **Governance declarations** (commit `9668be0`): the MDV1 PR scope declared in the HTF surface guards exactly per the Issue #340 precedent — default-deny semantics and frozen fingerprints UNTOUCHED; the workflow's `PHASE2_EXACT_PATHS` mirrors the isolation gate (drift guard green).
6. **Offline load test** (commit `397f7b7`): full Issue #343 metric set in `reports/mdv1_load_test_v1_results.json`.

### Codex review fixes — CONFIRMED
- **P1 candle normalization**: real `app.models.Candle` dataclass objects (BybitClient `get_klines()`/`get_klines_range()`) crashed the provider (`bar[0]`/`list(bar)` → `TypeError`). New `app/market_data/mdv1/rows.py` normalizes Candle objects, raw Bybit rows (incl. string values), dict rows and canonical rows to one canonical shape at every boundary; turnover kept ONLY when the source carries it (never faked); garbage rows raise (fail-closed) instead of being silently dropped. Tests use REAL `app.models.Candle` objects: `tests/test_mdv1_review_fix_candle_normalization_v1.py`.
- **P2 decision cutoff**: the cutoff now binds EVERY data path — including the bounded REST fallback after a failed lease acquisition (pre-fix the fallback served its freshly fetched entry unchecked). Data received after the decision timestamp is stored for later decisions, never served to that one (`status="late"`, `mdc_stale_reject_total`). Tests: `tests/test_mdv1_review_fix_decision_cutoff_v1.py`.
- **P2 empty historical response**: an empty payload forms the FULL expected missing-timestamp list (no false `coverage_valid=True`); missing candles stay visible in `gaps` (never masked, never filled); an INCOMPLETE historical range is NEVER cached as an immutable entry (`mdc_incomplete_not_cached_total`, `MDC_INCOMPLETE_NOT_CACHED_V1` journal) so a frozen partial cannot hide candles from later decisions. One regression test per defect: `tests/test_mdv1_review_fix_empty_history_v1.py`.

### Test results (Python 3.13.17, pytest 9.2.0)
- MDV1 suite (contract/store/lease, provider, multiprocess, candle30, frozen fingerprints + 3 review-fix files): **99 passed**.
- Governance (isolation + scope routing + systemd/bybit wiring): **90 passed**.
- #340/#345 compatibility (trading equivalence, shared-limiter alignment, retry budget x2, order-submit guard x2, global limiter, review tools/routing): **256 passed, 1 skipped**.
- Full suite vs current main: **0 candidate-only failures** (integration 74 failed / 8720 passed / 469 skipped / 173 errors vs baseline 75 / 8572 / 468 / 168 — the +5 errors are pre-existing Windows collection failures verified identical on `main`; comparison: `reports/mdv1_fullsuite_comparison_v1.txt`).
- Frozen fingerprints (`tests/test_mdv1_frozen_fingerprints_v1.py`): all frozen ME modules sha256-identical to baseline — engines untouched.

### Load test (MODELED OFFLINE — NOT a confirmed production economy)
`reports/mdv1_load_test_v1_results.json` (simulated client, synthetic bars, fixed REST latency):
- baseline REST requests (no-cache model): **14 963**; optimized: **18**; duplicate requests avoided: **14 945** (99.88 % modeled).
- cache hit ratio: warm 98.1 %, steady 99.95 %, stampede burst 99.7 %.
- latency: p50 0.49 ms / p95 2.08 ms / p99 21.9 ms (steady-adjacent warm); burst p50 2.75 / p95 6.33 / p99 9.45 ms.
- lease contention: 16 threads on ONE key → **1 REST fill, 15 coalesced**.
- missing data: gap-injection phase → detection rate **1.0**, masked candles **0**.
- cutoff violations: **0** (0 rows served past the decision cutoff).

### Constraints respected
- No trading logic / engines / entry-exit / SL-TP / risk / PnL / experiment registry / freeze-timestamp changes; frozen modules byte-identical (T12).
- No migrations; no production config / DB / systemd changes; no live API calls; #330 candle30 source NOT activated; all production consumers stay disabled.
- Production deployment: **NOT AUTHORIZED** by this PR (rollout R0-R5 + rollback runbook: `docs/issue343_rollout_rollback_runbook_v1.md`).
- Funding Optimization (#342) and the parallel #341 funding-feed track are NOT included.

### Known limitations
- No GitHub credentials in the authoring sandbox: the branch must be pushed and the PR created from an environment with PR-write scope (helper: `analysis/issue343_impl/create_pr_343_final_integration.py`).
- REST savings are MODELED offline; production measurement belongs to rollout R0-R5, not to this PR.
"""

proc = subprocess.run(
    ["git", "credential", "fill"],
    input="protocol=https\nhost=github.com\n", capture_output=True, text=True,
)
creds = dict(l.split("=", 1) for l in proc.stdout.splitlines() if "=" in l)
token = creds.get("password", "")

if not token:
    print("NO STORED GITHUB CREDENTIALS — create the PR manually:")
    print(COMPARE_URL)
    raise SystemExit(1)

req = urllib.request.Request(
    "https://api.github.com/repos/eignat88/trad_bot/pulls",
    data=json.dumps({
        "title": "feat(#343): SHARED_MARKET_DATA_CACHE_V1 (MDV1) final integration + review fixes",
        "head": BRANCH,
        "base": "main",
        "body": body,
    }).encode(),
    headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "dsh-issue343",
    },
    method="POST",
)
try:
    with urllib.request.urlopen(req) as resp:
        data = json.load(resp)
        print("PR CREATED:", data["html_url"])
        print("number:", data["number"], "state:", data["state"])
except urllib.error.HTTPError as exc:
    print("PR CREATION FAILED:", exc.code, exc.read().decode()[:300])
    print("create manually:", COMPARE_URL)
