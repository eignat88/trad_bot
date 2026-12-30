"""IR-09: count panels whose SQL references schemas outside grafana_reader's grants."""
import json
import pathlib

ROOT = pathlib.Path(r"D:\py_pro\trad_bot_issue373")
J = ROOT / "app/research/me_inverse_short_non_crypto_prospective_oos_v1/grafana/me_inverse_short_non_crypto_oos_v1.json"
dash = json.loads(J.read_text(encoding="utf-8"))
upstream, other = [], []
for p in dash.get("panels", []):
    if p.get("type") == "row":
        continue
    sqls = "\n".join(t.get("rawSql", "") for t in p.get("targets", []) or [])
    if "research_me_upstream_coverage" in sqls:
        upstream.append((p.get("id"), p.get("title")))
    for schema in ("dds.", "mart.", "research.", "analytics.", "market."):
        if schema in sqls:
            other.append((p.get("id"), p.get("title"), schema))
print("panels referencing research_me_upstream_coverage:", len(upstream))
for row in upstream:
    print("  ", row)
print("panels referencing other ungranted schemas:", len(other))
for row in other[:20]:
    print("  ", row)
