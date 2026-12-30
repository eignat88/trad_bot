"""IR-09: extract rawSql of specific panels for PIT review."""
import json
import pathlib
import sys

ROOT = pathlib.Path(r"D:\py_pro\trad_bot_issue373")
J = ROOT / "app/research/me_inverse_short_non_crypto_prospective_oos_v1/grafana/me_inverse_short_non_crypto_oos_v1.json"
dash = json.loads(J.read_text(encoding="utf-8"))
want = {int(x) for x in sys.argv[1:]}
for p in dash.get("panels", []):
    if p.get("type") == "row":
        continue
    if p.get("id") in want:
        print("=" * 30, "PANEL", p.get("id"), "-", p.get("title"))
        for t in p.get("targets", []) or []:
            if t.get("rawSql"):
                print(t["rawSql"][:1800])
                print("---")
