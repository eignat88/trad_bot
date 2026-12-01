#!/bin/bash
# Issue #340 review-fix Linux validation (T12 + profile) on the clean PR head
set -u
REPO=""
for d in /tmp/trad_bot_issue340* /tmp/issue340* /root/trad_bot /tmp/trad_bot*; do
  if [ -e "$d/.git" ]; then
    if git -C "$d" remote get-url origin 2>/dev/null | grep -q trad_bot; then
      REPO="$d"; break
    fi
  fi
done
if [ -z "$REPO" ]; then
  cd /tmp && git clone --depth 50 https://github.com/eignat88/trad_bot.git trad_bot_pr345_clean && REPO=/tmp/trad_bot_pr345_clean
fi
echo "REPO=$REPO"
cd "$REPO"
git fetch origin feat/issue340-me-runtime-telemetry-extension-v1 2>&1 | tail -1
git checkout -q -B pr345_clean FETCH_HEAD 2>&1 | tail -1
echo "HEAD=$(git log --oneline -1)"
echo "=== T12 digests on Linux (LF checkout) ==="
python3 - <<'PYEOF'
import hashlib
for rel in ("app/paper/me_long_v2_inverse_short_v3/models.py",
            "app/paper/me_long_v2_inverse_short_v3/engine.py",
            "app/paper/me_long_v2_inverse_short_oos2_v2/engine.py"):
    data = open(rel, "rb").read()
    lf = data.replace(b"\r\n", b"\n")
    crlf = lf.replace(b"\n", b"\r\n")
    print(rel, "raw", hashlib.sha256(data).hexdigest()[:16],
          "lf", hashlib.sha256(lf).hexdigest()[:16],
          "crlf", hashlib.sha256(crlf).hexdigest()[:16])
PYEOF
echo "=== pytest: T12 + review-fix profile ==="
PY=python3
$PY -m pytest --version >/dev/null 2>&1 || PY=.venv/bin/python
$PY -m pytest tests/test_mdv1_frozen_fingerprints_v1.py \
  tests/test_issue340_runtime_telemetry_extension_v1.py \
  tests/test_issue340_trading_equivalence_v1.py \
  tests/test_issue340_review_tools_and_routing_v1.py \
  tests/test_issue340_me_runtime_shared_limiter_alignment_v1.py \
  tests/test_bybit_api_telemetry_v1.py -q -p no:cacheprovider 2>&1 | tail -6
echo "=== collector threshold ids unchanged (9000/3000) ==="
grep -n "9000\|3000" scripts/me_shared_limiter_stage0_baseline_v1.py | head -6
echo "VPS_VALIDATION_DONE"
