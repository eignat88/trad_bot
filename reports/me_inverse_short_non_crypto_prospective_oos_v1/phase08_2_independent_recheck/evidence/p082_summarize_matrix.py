import io
import json
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
p = (r"D:\py_pro\trad_bot_issue373\reports\me_inverse_short_non_crypto_prospective_oos_v1"
     r"\phase08_2_independent_recheck\evidence\p082_runtime_write_matrix.json")
d = json.load(open(p, encoding="utf-8"))
for r in d["write_surface"]:
    print("%s %-11s %-8s %s" % (r["id"], r["result"], r.get("sqlstate", "-"), r["origin"][:88]))
print()
for r in d["negative_probes"]:
    print("%s %-22s %-8s %s" % (r["id"], r["result"], r.get("sqlstate", "-"), r["sql"][:70]))
print()
for k, v in d.items():
    if k.endswith("_after") or "left_behind" in k:
        print(k, "=", v)
