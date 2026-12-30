import io
import json
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
base = (r"D:\py_pro\trad_bot_issue373\reports\me_inverse_short_non_crypto_prospective_oos_v1"
        r"\phase08_2_independent_recheck\evidence")
d = json.load(open(base + "\\" + sys.argv[1], encoding="utf-8"))
for k, v in d.items():
    print("== %s ==" % k)
    if isinstance(v, dict):
        for k2, v2 in v.items():
            s = json.dumps(v2, ensure_ascii=False, default=str)
            print("   %-32s %s" % (k2, s[:220]))
    else:
        print("   %s" % json.dumps(v, ensure_ascii=False, default=str)[:300])
