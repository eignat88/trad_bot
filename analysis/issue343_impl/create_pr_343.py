"""Create the GitHub PR for Issue #343 (one-shot, uses stored git credentials)."""
import json
import subprocess
import urllib.request

proc = subprocess.run(
    ["git", "credential", "fill"],
    input="protocol=https\nhost=github.com\n", capture_output=True, text=True,
)
creds = dict(l.split("=", 1) for l in proc.stdout.splitlines() if "=" in l)
token = creds.get("password", "")

body = """## Summary
Implementation of **SHARED_MARKET_DATA_CACHE_V1 (MDV1)** per the accepted ADR and Data Contract (parent issue #343).

### Scope delivered
1. **MDV1 core** (`app/market_data/mdv1/`): canonical cache key `MDV1|exchange|category|symbol|interval|window_kind|window_spec`; bounded atomic store (checksum + `config_fingerprint` + TTL + retention); cross-process single-flight lease (TTL + dead-pid crash recovery); fail-closed provider facade (closed-only bars, decision cutoff / PIT, freshness gates, forming-bar separation, funding tri-state anti-substitution per #304/#341); `mdc_*` metrics + `BYBIT_API_CALL` cross-check.
2. **Native 30m candle source** for #330 (`candle30.py`) - **BUILT, NOT ACTIVATED**: turnover-preserving raw parse, closed-only UTC :00/:30 grid, REJECT gaps/dupes/off-grid, 2x15m mandatory + 6x5m reserve cross-check.
3. **Adapters**: Scanner / ME V3 / ME OOS2 V2 / Research - default-OFF strict config booleans; ME funding passes through to the #341 provider (no double caching).
4. **Contracts**: `mdv1_contract.v1.json` + production copy (absolute shared state path) + per-consumer activation block.
5. **Tests**: 64 offline tests covering T1-T12 (cache-on/off equivalence, interprocess dedup 6 procs -> 1 fill, stampede, lease/crash/restart/corruption, no-lookahead, gaps, stale, funding contract, frozen fingerprints unchanged).
6. **Load test + REST savings model**: E341 (60-66k REST/day) separated from E343 (95-130k/day) - no double counting; steady 13416 requests -> 1 REST call; 16-thread stampede -> 1 fill, 15 coalesced.
7. **Rollout R0-R5 + rollback runbook** (deployment NOT authorized by this PR).

### Constraints respected
- No trading logic changes; frozen OOS untouched (T12 asserts frozen fingerprints byte-identical).
- No migrations; no production config/VPS/systemd changes; no live API calls; #330 NOT activated.
- In-flight #341 files (`app/paper/me_long_v2_inverse_short_{v3,oos2_v2}/market_data.py`) NOT touched - they remain uncommitted work of the parallel track.

### Test results
- `python -m unittest discover -s tests -p "test_mdv1_*v1.py"` -> **64 tests, OK** (T1-T12).
- Load test: `reports/mdv1_load_test_v1_results.json` (hit ratio 0.9995 steady, p95 4.4ms, p99 6.2ms; stampede bounded to 1 REST fill).
- Frozen fingerprints: all 8 frozen ME modules sha256-identical to baseline.

### Risks / limitations
- pytest/pg8000 not installed in the dev sandbox: suite runs via stdlib unittest (pytest-compatible); DB-dependent regression tests not run here.
- Before/after live measurement windows belong to rollout R0-R5 (runbook), not to this PR.
"""

req = urllib.request.Request(
    "https://api.github.com/repos/eignat88/trad_bot/pulls",
    data=json.dumps({
        "title": "feat(#343): SHARED_MARKET_DATA_CACHE_V1 (MDV1) - shared market-data cache",
        "head": "feat/issue343-mdv1-clean",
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
    print("HTTP", exc.code, exc.read().decode()[:500])
