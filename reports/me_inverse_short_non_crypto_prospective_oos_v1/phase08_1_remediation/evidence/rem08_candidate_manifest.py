"""Phase 08.1 REM-08 — remediated-candidate manifest + diff vs Phase 08.

Recomputes SHA-256 for every file of the Phase 08 CANDIDATE_SHA256SUMS.csv
(same groups, same order), appends the NEW Phase 08.1 files, and records the
exact diff (changed / added / missing) as evidence that only the Grafana
reporting path and its acceptance tests changed — trading, replay and
statistical code stay byte-identical to the accepted baseline.

Usage: python rem08_candidate_manifest.py
Writes: ../CANDIDATE_SHA256SUMS.csv and rem08_candidate_diff.json
"""
import csv
import hashlib
import json
import pathlib
import sys

ROOT = pathlib.Path(r"D:\py_pro\trad_bot_issue373")
OLD = ROOT / (
    "reports/me_inverse_short_non_crypto_prospective_oos_v1/"
    "phase08_independent_technical_acceptance/CANDIDATE_SHA256SUMS.csv"
)
OUT_DIR = ROOT / (
    "reports/me_inverse_short_non_crypto_prospective_oos_v1/phase08_1_remediation"
)
OUT = OUT_DIR / "CANDIDATE_SHA256SUMS.csv"
DIFF = OUT_DIR / "evidence" / "rem08_candidate_diff.json"

#: Files added by Phase 08.1 (group, path).
NEW_FILES = [
    ("migrations", r"sql\migrations\107_me_inverse_short_non_crypto_prospective_oos_v1_grafana_monitoring_grants.sql"),
    ("rollback", r"sql\rollback\107_me_inverse_short_non_crypto_prospective_oos_v1_grafana_monitoring_grants_rollback.sql"),
    ("tests", r"tests\test_me_inverse_short_non_crypto_phase08_1_grafana_reader_acceptance_v1.py"),
]


def sha256(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> None:
    old_rows = list(csv.DictReader(OLD.read_text(encoding="utf-8-sig").splitlines()))
    old_map = {r["file"]: r for r in old_rows}

    new_rows, changed, missing = [], [], []
    for row in old_rows:
        rel = row["file"]
        path = ROOT / rel
        if not path.exists():
            missing.append(rel)
            continue
        digest = sha256(path)
        size = path.stat().st_size
        new_rows.append({"group": row["group"], "file": rel,
                         "sha256": digest, "size_bytes": size})
        if digest != row["sha256"]:
            changed.append({"file": rel,
                            "before": row["sha256"], "after": digest,
                            "size_before": int(row["size_bytes"]), "size_after": size})

    added = []
    for group, rel in NEW_FILES:
        path = ROOT / rel
        assert path.exists(), rel
        digest = sha256(path)
        new_rows.append({"group": group, "file": rel,
                         "sha256": digest, "size_bytes": path.stat().st_size})
        added.append(rel)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["group", "file", "sha256", "size_bytes"])
        for row in new_rows:
            writer.writerow([row["group"], row["file"], row["sha256"], row["size_bytes"]])

    diff = {
        "baseline_manifest": str(OLD.relative_to(ROOT)),
        "baseline_rows": len(old_rows),
        "new_rows": len(new_rows),
        "changed": changed,
        "added": added,
        "missing": missing,
        "trading_replay_code_unchanged": not any(
            c["file"].startswith("app\\research\\me_inverse_short_non_crypto_prospective_oos_v1\\")
            and not c["file"].endswith("build_dashboard.py")
            and "\\grafana\\" not in c["file"]
            for c in changed
        ),
    }
    DIFF.write_text(json.dumps(diff, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({k: v for k, v in diff.items() if k != "changed"}, indent=2))
    for c in changed:
        print("CHANGED:", c["file"])
    if missing:
        print("MISSING:", missing, file=sys.stderr)


if __name__ == "__main__":
    main()
