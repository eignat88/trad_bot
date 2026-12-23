"""Issue #362 (IR-01) — EQ deployment artifact hash verification.

Repeatable verifier for the canonical LF SHA256 manifest pinned in
``reports/issue362/eq_deployment_rollback_plan_v1.md`` (section 16).

Reviewed artifact reference (Git commit):

    319d8bfc04f0a9c377be2cd3f763cf1acd0bed6d

Expected hash source: the Git BLOB objects of that commit (canonical LF
bytes).  The working tree is compared after CRLF-to-LF normalization
(source parity only); backups must retain the original raw bytes and raw
hashes; an installed artifact must BE canonical LF and match the raw
SHA256 exactly.

Usage (from the repository root):

    python scripts/issue362_eq_artifact_hash_verify_v1.py
    python scripts/issue362_eq_artifact_hash_verify_v1.py --installed-dir /opt/trad_bot/.../me_entry_quality_prospective_oos_v1

Exit codes: 0 = all checks passed, 2 = NO_GO (any mismatch).
No network access, no database access, no credentials.
"""
from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
from pathlib import Path

REVIEWED_COMMIT = "319d8bfc04f0a9c377be2cd3f763cf1acd0bed6d"
PACKAGE_DIR = "app/research/me_entry_quality_prospective_oos_v1"

# Canonical LF SHA256 per file, verified against the Git blobs of
# REVIEWED_COMMIT (see reports/issue362/eq_independent_review_remediation_v1.md).
EXPECTED_LF_SHA256 = {
    "runtime_service.py":
        "3d57eace66ac8bf478beeb5428ef6cf341baeac404d525bc026f5e0240bfa03d",
    "observation_capture.py":
        "d512846891d40037ae9ef6099d1de89a51dd5000b550f2cef919a43cca799c7f",
    "persistence.py":
        "d218e7b42b64ebd51a6ba4da1438a93c4853e3e99fdb2820cdf64956be86ce22",
    "decision_index.py":
        "2f9252bafd503c398dd52ff123d681f7489b2683f0ea7c81b61ddd505903e3c6",
}


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def to_canonical_lf(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n")


def git_blob(commit: str, path: str) -> bytes:
    proc = subprocess.run(
        ["git", "cat-file", "blob", f"{commit}:{path}"],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"git cat-file failed for {commit}:{path}: "
            f"{proc.stderr.decode('utf-8', 'replace').strip()}"
        )
    return proc.stdout


def check(name: str, actual: str, expected: str) -> bool:
    ok = actual == expected
    flag = "OK  " if ok else "FAIL"
    print(f"[{flag}] {name}")
    print(f"       expected {expected}")
    print(f"       actual   {actual}")
    return ok


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--installed-dir",
        default=None,
        help="Also verify raw bytes of the INSTALLED files in this "
             "directory (must be canonical LF and hash-identical).",
    )
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parents[1]
    all_ok = True

    print(f"Reviewed artifact reference: {REVIEWED_COMMIT}")
    print("Expected hash source: Git blobs (canonical LF)")
    print()

    # 1. Git blob (source of truth) must match the pinned manifest.
    for filename, expected in EXPECTED_LF_SHA256.items():
        path = f"{PACKAGE_DIR}/{filename}"
        try:
            blob = git_blob(REVIEWED_COMMIT, path)
        except RuntimeError as exc:
            print(f"[FAIL] {path}: {exc}")
            all_ok = False
            continue
        all_ok = check(f"git blob {path}", sha256_bytes(blob), expected) \
            and all_ok

    print()

    # 2. Working tree source parity (CRLF -> LF normalized).
    for filename, expected in EXPECTED_LF_SHA256.items():
        worktree = repo_root / PACKAGE_DIR / filename
        if not worktree.is_file():
            print(f"[FAIL] missing working-tree file {worktree}")
            all_ok = False
            continue
        normalized = sha256_bytes(to_canonical_lf(worktree.read_bytes()))
        all_ok = check(
            f"worktree (CRLF->LF) {filename}", normalized, expected
        ) and all_ok

    # 3. Optional: installed artifacts must be canonical LF, raw bytes.
    if args.installed_dir:
        print()
        installed_dir = Path(args.installed_dir)
        for filename, expected in EXPECTED_LF_SHA256.items():
            installed = installed_dir / filename
            if not installed.is_file():
                print(f"[FAIL] missing installed file {installed}")
                all_ok = False
                continue
            raw = installed.read_bytes()
            raw_hash = sha256_bytes(raw)
            is_lf = b"\r\n" not in raw
            ok = raw_hash == expected and is_lf
            print(f"[{'OK  ' if ok else 'FAIL'}] installed {filename} "
                  f"(canonical_lf={is_lf})")
            print(f"       expected {expected}")
            print(f"       actual   {raw_hash}")
            all_ok = ok and all_ok

    print()
    if all_ok:
        print("ARTIFACT_HASH_VERIFICATION_PASS")
        return 0

    print("ARTIFACT_HASH_VERIFICATION_NO_GO")
    return 2


if __name__ == "__main__":
    sys.exit(main())
