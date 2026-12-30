"""IR-09: locate COALESCE(valuation_price,0) usage context in panel SQL."""
import json
import pathlib

ROOT = pathlib.Path(r"D:\py_pro\trad_bot_issue373")
J = ROOT / "app/research/me_inverse_short_non_crypto_prospective_oos_v1/grafana/me_inverse_short_non_crypto_oos_v1.json"
dash = json.loads(J.read_text(encoding="utf-8"))
for p in dash.get("panels", []):
    if p.get("type") == "row":
        continue
    for t in p.get("targets", []) or []:
        sql = t.get("rawSql", "")
        idx = 0
        while True:
            i = sql.find("COALESCE(valuation_price, 0)", idx)
            if i < 0:
                break
            print("=" * 20, "PANEL", p.get("id"), "-", p.get("title"))
            print("...", sql[max(0, i - 350):i + 120].replace("\n", " "), "...")
            print()
            idx = i + 1
