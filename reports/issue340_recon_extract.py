"""Issue #340 / 4.4 reconciliation extract — prints the accounting block."""
import json
import sys

with open(sys.argv[1], "r", encoding="utf-8") as fh:
    data = json.load(fh)

print("top-level keys:", sorted(data.keys()))
metrics = data.get("metrics") or data
api = metrics.get("api") or {}
print("api keys:", sorted(api.keys()))
print("=== api accounting (Issue #340 / 4.4) ===")
print(json.dumps(api.get("accounting"), indent=2, sort_keys=True))
print("logical_requests:", api.get("logical_requests"))
print("http_attempts:", api.get("http_attempts"))
print("retries:", api.get("retries"))
print("pre_send_skips:", api.get("pre_send_skips"))
print("queue_telemetry:", json.dumps(api.get("queue_telemetry"), indent=2, sort_keys=True))
print("=== me exit evaluation ===")
for svc, data in (metrics.get("me") or {}).items():
    if not isinstance(data, dict):
        continue
    keys = (
        "exit_evaluation_coverage", "exit_evaluation_source",
        "exit_evaluation_failures", "exit_evaluation_deferred",
        "freshness_evidence", "price_freshness_age_ms",
    )
    print(svc, {k: data.get(k) for k in keys})
