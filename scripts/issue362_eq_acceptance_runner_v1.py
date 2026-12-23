"""Issue #362 (IR-02) — EQ acceptance runner with provenance manifest.

Runs the discovered EQ regression selection against an INDEPENDENTLY
VERIFIED disposable PostgreSQL cluster and records provenance DURING
execution (never retrospectively).

Isolation contract (fail closed):

    configured host/port : 127.0.0.1:55455
    verified server port : SELECT inet_server_port() must equal 55455
    verified data dir    : pg_settings.data_directory must equal the
                           expected disposable cluster directory
    verified listen addr : pg_settings.listen_addresses must be 127.0.0.1

If isolation cannot be confirmed the runner writes a NO_GO manifest and
exits with code 3 WITHOUT executing any test.

Secrets policy: the manifest stores only non-secret configuration
(host, port, auth mode). It never stores passwords, credentials or
unsanitized connection strings.

Usage (from the repository root):

    python scripts/issue362_eq_acceptance_runner_v1.py run \
        --label eq_remediation_acceptance_v1 \
        --junit reports/issue362/eq_remediation_acceptance_v1.xml \
        --manifest reports/issue362/eq_remediation_acceptance_v1.manifest.json \
        --expected-data-dir var/review_pg_55455/data \
        tests/test_....py ...

    python scripts/issue362_eq_acceptance_runner_v1.py verify \
        --manifest reports/issue362/eq_remediation_acceptance_v1.manifest.json \
        --expected-data-dir var/review_pg_55455/data

Exit codes: 0 = PASS, pytest's own exit code after a verified run,
2 = verification mismatch, 3 = PostgreSQL isolation NO_GO.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

SCHEMA = "issue362-eq-acceptance-manifest-v1"

EXPECTED_HOST = "127.0.0.1"
EXPECTED_PORT = 55455
# Non-secret environment injected into the pytest subprocess.
TEST_ENV = {
    "ME_PQO_TEST_HOST": EXPECTED_HOST,
    "ME_PQO_TEST_PORT": str(EXPECTED_PORT),
    "TEST_DB_HOST": EXPECTED_HOST,
    "TEST_DB_PORT": str(EXPECTED_PORT),
}
AUTH_MODE = "local-trust-no-password"   # nothing to store, nothing to leak


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_capture(argv: list[str], env: dict | None = None) -> tuple[int, str]:
    proc = subprocess.run(argv, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=env)
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def git_info() -> dict:
    def out(args: list[str]) -> str:
        return subprocess.run(["git", *args], capture_output=True, text=True,
                              encoding="utf-8", errors="replace").stdout.strip()

    status = out(["status", "--porcelain"])
    return {
        "commit": out(["rev-parse", "HEAD"]),
        "branch": out(["rev-parse", "--abbrev-ref", "HEAD"]),
        "status_porcelain": status.splitlines() if status else [],
        "dirty": bool(status),
    }


def verify_postgres(expected_data_dir: Path) -> dict:
    """Independent isolation check. Never raises; returns a verdict dict."""
    try:
        import psycopg2
    except Exception as exc:  # noqa: BLE001
        return {"isolation_status": "NO_GO",
                "detail": f"psycopg2 unavailable: {exc}"}
    try:
        conn = psycopg2.connect(host=EXPECTED_HOST, port=EXPECTED_PORT,
                                dbname="postgres", user="postgres",
                                connect_timeout=5)
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute("select inet_server_port()")
            server_port = cur.fetchone()[0]
            cur.execute("select name, setting from pg_settings "
                        "where name in ('data_directory', 'listen_addresses', 'port')")
            settings = dict(cur.fetchall())
        conn.close()
    except Exception as exc:  # noqa: BLE001
        return {"isolation_status": "NO_GO",
                "detail": f"{type(exc).__name__}: {exc}"}

    data_dir = settings.get("data_directory", "")
    listen = settings.get("listen_addresses", "")
    problems = []
    if server_port != EXPECTED_PORT:
        problems.append(f"inet_server_port={server_port} != {EXPECTED_PORT}")
    if int(settings.get("port", -1)) != EXPECTED_PORT:
        problems.append(f"pg port setting={settings.get('port')}")
    if Path(data_dir).resolve() != expected_data_dir.resolve():
        problems.append(f"data_directory={data_dir} != {expected_data_dir}")
    if listen != EXPECTED_HOST:
        problems.append(f"listen_addresses={listen} != {EXPECTED_HOST}")

    verdict = {
        "configured_host": EXPECTED_HOST,
        "configured_port": EXPECTED_PORT,
        "verified_server_port": server_port,
        "verified_data_directory": data_dir,
        "verified_listen_addresses": listen,
        "auth": AUTH_MODE,
        "isolation_status": "VERIFIED" if not problems else "NO_GO",
    }
    if problems:
        verdict["detail"] = "; ".join(problems)
    return verdict


def junit_counts(path: Path) -> dict:
    root = ET.parse(path).getroot()
    totals = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    for suite in suites:
        for key in totals:
            totals[key] += int(suite.attrib.get(key, 0) or 0)
    return totals


def junit_skipped_messages(path: Path) -> list[str]:
    root = ET.parse(path).getroot()
    messages = []
    for node in root.iter("skipped"):
        messages.append(node.attrib.get("message") or "")
    return messages


# A skip carrying this marker means a database fixture never reached the
# verified cluster (wrong port / unreachable) — the run is NOT evidence.
DB_UNREACHABLE_MARKERS = ("PostgreSQL unreachable", "unreachable at")


def console_summary(output: str, limit: int = 20) -> list[str]:
    lines = [line.rstrip() for line in output.splitlines() if line.strip()]
    return lines[-limit:]


def write_manifest(path: Path, manifest: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")


def cmd_run(args: argparse.Namespace) -> int:
    repo_root = Path(__file__).resolve().parents[1]
    junit_path = Path(args.junit)
    manifest_path = Path(args.manifest)
    expected_data_dir = Path(args.expected_data_dir)
    test_files = args.test_files

    for rel in test_files:
        if not (repo_root / rel).is_file():
            print(f"NO_GO: selected test file not found: {rel}")
            return 3

    manifest: dict = {
        "schema": SCHEMA,
        "label": args.label,
        "git": git_info(),
        "test_files": test_files,
        "command": {
            "argv": [sys.executable, "-m", "pytest", *test_files,
                     "-q", "--junitxml", str(junit_path)],
            "cwd": str(repo_root),
            "env": dict(TEST_ENV),          # non-secret subset only
        },
        "versions": {
            "python": sys.version.split()[0],
            "pytest": _pytest_version(),
        },
    }

    # 1) Isolation gate — BEFORE any test executes.
    pg = verify_postgres(expected_data_dir)
    manifest["postgres"] = pg
    if pg.get("isolation_status") != "VERIFIED":
        manifest["status"] = "NO_GO"
        manifest["timing"] = {"started_utc": utc_now(),
                              "completed_utc": utc_now()}
        manifest["result"] = {"executed": False,
                              "detail": pg.get("detail", "isolation failed")}
        write_manifest(manifest_path, manifest)
        print(f"NO_GO: PostgreSQL isolation not confirmed: {pg.get('detail')}")
        return 3

    # 2) Execute with provenance recorded during execution.
    #    Inject the verified test environment BOTH into our own process
    #    and explicitly into the pytest subprocess, so no fixture can
    #    silently fall back to a default port.
    os.environ.update(TEST_ENV)
    env = dict(os.environ)
    env.update(TEST_ENV)
    started = utc_now()
    print(f"[{started}] isolation VERIFIED "
          f"(port {pg['verified_server_port']}, "
          f"data_dir {pg['verified_data_directory']})")
    print(f"running: {' '.join(manifest['command']['argv'])}")
    exit_code, output = run_capture(manifest["command"]["argv"], env=env)
    completed = utc_now()

    manifest["timing"] = {"started_utc": started, "completed_utc": completed}
    result: dict = {
        "executed": True,
        "exit_code": exit_code,
        "console_summary": console_summary(output),
    }
    exit_return = exit_code
    if junit_path.is_file():
        result["junit_xml"] = str(junit_path)
        result["junit_sha256"] = sha256_file(junit_path)
        result.update(junit_counts(junit_path))
        # Integrity guard: a database fixture that never reached the
        # verified cluster invalidates the run even when pytest is green.
        db_skips = [
            message for message in junit_skipped_messages(junit_path)
            if any(marker in message for marker in DB_UNREACHABLE_MARKERS)
        ]
        result["skipped_db_unreachable"] = len(db_skips)
        if db_skips:
            result["integrity"] = (
                f"{len(db_skips)} database test(s) skipped as unreachable "
                "— the selection did NOT exercise the verified cluster"
            )
    else:
        result["junit_xml"] = None
        result["detail"] = "JUnit XML not produced"
        exit_return = exit_return or 4
    manifest["result"] = result

    if exit_code != 0:
        manifest["status"] = "FAIL"
    elif result.get("skipped_db_unreachable"):
        manifest["status"] = "FAIL"
        exit_return = exit_return or 4
    else:
        manifest["status"] = "PASS"
    write_manifest(manifest_path, manifest)

    print(output)
    print(f"[{completed}] exit_code={exit_code} "
          f"status={manifest['status']} manifest={manifest_path}")
    if result.get("integrity"):
        print(f"INTEGRITY_FAIL: {result['integrity']}")
    return exit_return


def cmd_verify(args: argparse.Namespace) -> int:
    manifest_path = Path(args.manifest)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    problems: list[str] = []

    if manifest.get("schema") != SCHEMA:
        problems.append(f"schema={manifest.get('schema')}")
    if manifest.get("status") not in ("PASS", "FAIL"):
        problems.append(f"status={manifest.get('status')}")
    if manifest.get("command", {}).get("env") != TEST_ENV:
        problems.append(
            f"recorded test env {manifest.get('command', {}).get('env')} "
            f"!= required {TEST_ENV}")

    git = git_info()
    if manifest.get("git", {}).get("commit") != git["commit"]:
        problems.append(
            f"manifest commit {manifest.get('git', {}).get('commit')} "
            f"!= current HEAD {git['commit']}")

    result = manifest.get("result", {})
    if result.get("skipped_db_unreachable"):
        problems.append(
            f"{result['skipped_db_unreachable']} database test(s) skipped "
            "as unreachable (run did not exercise the verified cluster)")
    junit_rel = result.get("junit_xml")
    if junit_rel:
        junit_path = Path(junit_rel)
        if not junit_path.is_file():
            problems.append(f"missing JUnit XML {junit_rel}")
        else:
            actual = sha256_file(junit_path)
            if actual != result.get("junit_sha256"):
                problems.append(
                    f"JUnit SHA256 mismatch: recorded "
                    f"{result.get('junit_sha256')} != actual {actual}")
            counts = junit_counts(junit_path)
            for key, value in counts.items():
                if result.get(key) != value:
                    problems.append(
                        f"{key} mismatch: recorded {result.get(key)} "
                        f"!= actual {value}")
    else:
        problems.append("manifest has no JUnit XML")

    pg_now = verify_postgres(Path(args.expected_data_dir))
    recorded_pg = manifest.get("postgres", {})
    for key in ("verified_server_port", "verified_data_directory",
                "verified_listen_addresses", "isolation_status"):
        if recorded_pg.get(key) != pg_now.get(key):
            problems.append(
                f"postgres.{key}: recorded {recorded_pg.get(key)} "
                f"!= now {pg_now.get(key)}")

    if problems:
        print("PROVENANCE_VERIFICATION_FAIL")
        for problem in problems:
            print(f"  - {problem}")
        return 2

    print("PROVENANCE_VERIFICATION_PASS")
    print(f"  manifest : {manifest_path}")
    print(f"  label    : {manifest.get('label')}")
    print(f"  commit   : {manifest['git']['commit']}")
    print(f"  branch   : {manifest['git']['branch']} "
          f"(dirty={manifest['git']['dirty']})")
    print(f"  timing   : {manifest['timing']['started_utc']} -> "
          f"{manifest['timing']['completed_utc']}")
    print(f"  result   : {result.get('tests')} tests, "
          f"{result.get('passed', 'n/a')} recorded exit_code="
          f"{result.get('exit_code')}, junit_sha256="
          f"{result.get('junit_sha256')}")
    print(f"  postgres : port {recorded_pg.get('verified_server_port')}, "
          f"data_dir {recorded_pg.get('verified_data_directory')}")
    return 0


def _pytest_version() -> str:
    try:
        import pytest
        return pytest.__version__
    except Exception:  # noqa: BLE001
        return "unavailable"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    run_p = sub.add_parser("run", help="verify isolation and run tests")
    run_p.add_argument("--label", required=True)
    run_p.add_argument("--junit", required=True)
    run_p.add_argument("--manifest", required=True)
    run_p.add_argument("--expected-data-dir", required=True)
    run_p.add_argument("test_files", nargs="+")
    run_p.set_defaults(func=cmd_run)

    verify_p = sub.add_parser("verify", help="verify a written manifest")
    verify_p.add_argument("--manifest", required=True)
    verify_p.add_argument("--expected-data-dir", required=True)
    verify_p.set_defaults(func=cmd_verify)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
